import contextlib
import importlib.util
import json
import pickle
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import DataLoader, TensorDataset
from plot_loss_history import plot_model_loss

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

MODEL_MODULE_PATH = PROJECT_ROOT / "model" / "model.py"
MODEL_SPEC = importlib.util.spec_from_file_location("gd_model_module", MODEL_MODULE_PATH)
if MODEL_SPEC is None or MODEL_SPEC.loader is None:
    raise ImportError(f"Could not load model module from {MODEL_MODULE_PATH}")

model_module = importlib.util.module_from_spec(MODEL_SPEC)
MODEL_SPEC.loader.exec_module(model_module)
Transformer = model_module.Transformer

checkpoint_name = None
do_load_checkpoint = input("Loading from a checkpoint?: ").upper()
if do_load_checkpoint in "YES":
    checkpoint_name = input("Checkpoint name?: ")

new_model_name = input("New model name?: ")

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"Using device: {device}")

# EFFICIENCY: MAX_SEQ_LENGTH (and therefore every tensor shape) is fixed across
# the whole run, so let cuDNN benchmark kernels once and reuse the fastest one
# instead of picking a generic algorithm on every call.
if device.type == "cuda":
    torch.backends.cudnn.benchmark = True

MODEL_ROOT = PROJECT_ROOT / "trained_models"
TRAIN_SET_PATH = PROJECT_ROOT / "training_data" / "compiled_dataset@2026-12-08" / "train_bpe_150.txt"
VALIDATION_SET_PATH = PROJECT_ROOT / "training_data" / "compiled_dataset@2026-11-23" / "validation_bpe_150.txt"

save_all_epochs = False
replace_better_models = False

if checkpoint_name:
    h_params = pickle.load(open(MODEL_ROOT / checkpoint_name / "h_params.pkl", "rb"))
    print(datetime.now())
    print(f"Loading model with...\n{h_params}")
else:
    
    h_params = {
            "D_MODEL": 240,
            "NUM_HEADS": 16,
            "NUM_LAYERS": 8,
            "D_FF": 2000,
            "MAX_SEQ_LENGTH": 500,
            "DROPOUT": .15,
            "BATCH_SIZE": 10,
            "ACCUMULATION_STEPS": 10,
            "STRIDE": 100,
            "EPOCHS": 500,
            "COMPLETED_EPOCHS": 0,
            "LR": 0.0004,
            "OBJECTS_OF_DATASET": 11716576, #2500000 
            "TRAINING_LOSS": None,
            "VALIDATION_LOSS": None,
            "LOSS_HISTORY": []
        }
    print(f"Training model with...\n{h_params}\n")


    
# Data Loading
with open(TRAIN_SET_PATH) as d, open(VALIDATION_SET_PATH) as v:
    train_content = d.read()
    val_content = v.read()

print(f"Objects available in dataset: {len([obj for obj in train_content.split(';') if obj.strip()])}")
train_objects = [obj for obj in train_content.split(";") if obj.strip()][:h_params["OBJECTS_OF_DATASET"]]
val_objects = [obj for obj in val_content.split(";") if obj.strip()] # Don't truncate eval data

vocab = {token: idx+1 for idx, token in enumerate(sorted(set(train_objects).union(set(val_objects))))}  # 0 reserved for padding
vocab_size = len(vocab) + 1  # +1 for padding token
print(f"Dataset size: {len(train_objects)}, Vocab size: {vocab_size}")

# Tokenize
train_num_seq = torch.tensor([vocab[obj] for obj in train_objects])
val_num_seq = torch.tensor([vocab[obj] for obj in val_objects])
start_idx = vocab["start"]


def make_seq2seq_windows(sequence, offset, max_seq_length, stride):
    if sequence.numel() - offset < 2 * max_seq_length:
        raise ValueError("Sequence must contain at least two full context windows")

    source_windows = sequence[offset:].unfold(0, max_seq_length, stride)
    target_windows = sequence[offset + max_seq_length:].unfold(0, max_seq_length, stride)
    return source_windows[:len(target_windows)].contiguous(), target_windows.contiguous()


# Model
transformer = Transformer(
    vocab_size, vocab_size,
    h_params["D_MODEL"], h_params["NUM_HEADS"], h_params["NUM_LAYERS"],
    h_params["D_FF"], h_params["MAX_SEQ_LENGTH"], h_params["DROPOUT"]
)

criterion = nn.CrossEntropyLoss(ignore_index=0)
optimizer = optim.Adam(transformer.parameters(), lr=h_params["LR"], betas=(0.9, 0.98), eps=1e-9)
transformer = transformer.to(device)

use_amp = device.type == "cuda"
scaler = torch.amp.GradScaler("cuda", enabled=use_amp) # type: ignore
autocast_ctx = (lambda: torch.amp.autocast("cuda")) if use_amp else contextlib.nullcontext # type: ignore

if checkpoint_name:
    checkpoint = torch.load(MODEL_ROOT / checkpoint_name / "transformer_checkpoint.pth", map_location=device)
    transformer.load_state_dict(checkpoint["model_state_dict"])
    optimizer.load_state_dict(checkpoint["optimizer_state_dict"])
    epoch = checkpoint['epoch']
    if use_amp and checkpoint.get("scaler_state_dict") is not None:
        scaler.load_state_dict(checkpoint["scaler_state_dict"])

# Training
transformer.train()

time_per_batch = timedelta()

stride  = h_params["STRIDE"]
print(f"Training with {h_params['OBJECTS_OF_DATASET']} objects, {len(vocab)} unique tokens, (stride={stride}).")
print(f"Epoch 0/{h_params['EPOCHS']} - Training Loss: N/A")

PRINT_EVERY = 5  # EFFICIENCY: flushing stdout on every single batch is real overhead at thousands of batches/epoch

for epoch in range(h_params["EPOCHS"]):

    offset = epoch % stride
    src_data, tgt_data = make_seq2seq_windows(
        train_num_seq, offset, h_params["MAX_SEQ_LENGTH"], stride
    )

    # DataLoader
    dataset = TensorDataset(src_data, tgt_data)
    loader_kwargs = dict(batch_size=h_params["BATCH_SIZE"], shuffle=True)
    if device.type == "cuda":
        loader_kwargs.update(pin_memory=True)
    training_loader = DataLoader(dataset, **loader_kwargs) # type: ignore
    batches_per_epoch = len(dataset)

    total_loss = torch.zeros((), device=device)
    i = 0

    optimizer.zero_grad(set_to_none=True)

    for batch_idx, (src_batch, tgt_batch) in enumerate(training_loader):

        batch_start = datetime.now()
        i += 1

        src_batch = src_batch.to(device, non_blocking=True)
        tgt_batch = tgt_batch.to(device, non_blocking=True)
        decoder_start = tgt_batch.new_full((tgt_batch.size(0), 1), start_idx)
        decoder_input = torch.cat((decoder_start, tgt_batch[:, :-1]), dim=1)

        # Forward pass
        with autocast_ctx():
            output = transformer(
                src_batch,
                decoder_input
            )

            loss = criterion(
                output.contiguous().view(-1, vocab_size),
                tgt_batch.contiguous().view(-1)
            )

        total_loss += loss.detach()
        loss = loss / h_params["ACCUMULATION_STEPS"]

        # Accumulate gradients
        scaler.scale(loss).backward()

        # Update model weights every ACCUMULATION_STEPS batches
        if (
            (batch_idx + 1) % h_params["ACCUMULATION_STEPS"] == 0
            or (batch_idx + 1) == len(training_loader)
        ):
            scaler.step(optimizer)
            scaler.update()
            optimizer.zero_grad(set_to_none=True)

        # Timing
        time_per_batch = (
            time_per_batch * (i - 1)
            + (datetime.now() - batch_start)
        ) / i

        time_per_epoch = (
            time_per_batch
            * batches_per_epoch
            / h_params["BATCH_SIZE"]
        )

        # redraw the progress line every PRINT_EVERY batches
        if i % PRINT_EVERY == 0 or i == len(training_loader):
            print(
                f"\rEpoch: "
                f"{(i * 100 * h_params['BATCH_SIZE'] / batches_per_epoch):.2f}%"
                f" -- Time per Epoch: {time_per_epoch}"
                f" -- Estimated Epoch Completion: "
                f"{datetime.now() + time_per_batch * (len(training_loader) - i)}"
                f" -- Estimated Total Completion: "
                f"{datetime.now() + time_per_epoch * (h_params['EPOCHS'] - epoch - 1)}",
                end="",
                flush=True
            )

    print(f"\n{datetime.now()}")

    # Calculate average loss
    h_params["TRAINING_LOSS"] = (total_loss / len(training_loader)).item()  # EFFICIENCY: single sync here instead of one per batch

    # print(
    #     f"Epoch {epoch + 1}/{h_params['EPOCHS']} "
    #     f"- Training Loss: {h_params['TRAINING_LOSS']:.4f}"
    # )

    # Validation
    transformer.eval()
    with torch.no_grad():
        total_val_loss = 0
        src_data, tgt_data = make_seq2seq_windows(
            val_num_seq, offset, h_params["MAX_SEQ_LENGTH"], stride
        )

        dataset = TensorDataset(src_data, tgt_data)
        loader_kwargs = dict(batch_size=h_params["BATCH_SIZE"], shuffle=True)
        if device.type == "cuda":
            loader_kwargs.update(pin_memory=True)
        validation_loader = DataLoader(dataset, **loader_kwargs) # type: ignore
        batches_per_epoch = len(dataset)
        current_batch = 0
        for batch_idx, (src_batch, tgt_batch) in enumerate(validation_loader):
            print(f"\rEvaluating Validation Loss... {(current_batch*100)/len(validation_loader):.2f}% complete", end = " ")
            src_batch = src_batch.to(device, non_blocking=True)
            tgt_batch = tgt_batch.to(device, non_blocking=True)
            decoder_start = tgt_batch.new_full((tgt_batch.size(0), 1), start_idx)
            decoder_input = torch.cat((decoder_start, tgt_batch[:, :-1]), dim=1)

            val_output = transformer(src_batch, decoder_input)

            # print(f"Loader length: {len(loader)}")
            # print(f"Val Output: {val_output.shape}")
            # print(f"src_data: {src_data.shape}")
            # print(f"tgt_data: {tgt_data.shape}")
            # print(f"src_batch: {src_data.shape}")
            # print(f"tgt_batch: {tgt_data.shape}")
            #print(f"srclen{len(src_data[h_params["OBJECTS_OF_DATASET"]:-1])}")
            #print(f"tgtlen{len(tgt_data[h_params["OBJECTS_OF_DATASET"]:-1])}")
            # print(f"val_output: {val_output}")

            val_loss = criterion(
                val_output.contiguous().view(-1, vocab_size),
                tgt_batch.contiguous().view(-1)
            )
            # print(f"Validation Loss: {val_loss.item():.4f}")
            total_val_loss += val_loss.item()
            current_batch += 1
    total_val_loss /= len(validation_loader)
    print()

    h_params["VALIDATION_LOSS"] = (total_val_loss)
    h_params["LOSS_HISTORY"].append((h_params["TRAINING_LOSS"], h_params["VALIDATION_LOSS"]))
    previous_best_validation_loss = min(
        (history[1] for history in h_params["LOSS_HISTORY"][:-1]),
        default=float("inf"),
    )
    
    print(f"Epoch {epoch + 1}/{h_params["EPOCHS"]} - Training Loss: {total_loss / len(training_loader):.4f} - Validation Loss: {total_val_loss:.4f}")
    
    # Save checkpoint for further use
    model_save_name = new_model_name
    if "COMPLETED_EPOCHS" in h_params:
        h_params["COMPLETED_EPOCHS"] += 1
        # Custom naming for saving all epochs of a model
        if save_all_epochs:
            model_save_name = new_model_name
            if "@epoch" in model_save_name:
                model_save_name = model_save_name[:model_save_name.index("-epoch")+1]
            model_save_name += f"@epoch={h_params['COMPLETED_EPOCHS']}"

    save_dir = MODEL_ROOT / model_save_name
    save_dir.mkdir(parents=False, exist_ok=True)
    best_model_path = save_dir / "transformer_best.pth"
    is_best_model = (
        replace_better_models
        or not best_model_path.is_file()
        or best_model_path.stat().st_size == 0
        or h_params["VALIDATION_LOSS"] <= previous_best_validation_loss
    )
    with (
            open(save_dir / "transformer_recent.pth", "wb") as recent_model_file,
            open(save_dir / "transformer_checkpoint.pth", "wb") as checkpoint_file,
            open(save_dir / "vocab.pkl", "wb") as vocab_file,
            open(save_dir / "h_params.pkl", "wb") as params_file,
            open(save_dir / "details.txt", "w") as details_file):
        checkpoint = {"epoch" : epoch,
                      "model_state_dict" : transformer.state_dict(),
                      "optimizer_state_dict" : optimizer.state_dict(),
                      "scaler_state_dict" : scaler.state_dict() if use_amp else None}  # EFFICIENCY: lets AMP resume correctly
        torch.save(checkpoint, checkpoint_file)
        pickle.dump(vocab, vocab_file)
        pickle.dump(h_params, params_file)
        json.dump(h_params, details_file)

        torch.save(transformer.state_dict(), recent_model_file)

    if is_best_model:
        torch.save(transformer.state_dict(), best_model_path)
        print("Best model updated for this epoch.")
    else:
        print(
            f"Best model unchanged: validation loss {h_params['VALIDATION_LOSS']:.6f}; "
            f"best so far {previous_best_validation_loss:.6f}."
        )

    # Plot loss history
    plot_model_loss(model_save_name)