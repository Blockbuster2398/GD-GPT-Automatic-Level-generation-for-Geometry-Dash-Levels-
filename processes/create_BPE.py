import sys
import datetime
import random
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

def get_pair_frequencies(vocab):
    pairs = Counter()

    for i in range(len(vocab) - 1):
        pair = (vocab[i], vocab[i + 1])
        pairs[pair] += 1

    return pairs

def merge_pair(vocab, pair):
    new_vocab = []
    i = 0

    while i < len(vocab):
        if i < len(vocab) - 1 and (vocab[i], vocab[i + 1]) == pair:
            new_vocab.append(vocab[i] + "|" + vocab[i + 1])
            i += 2
        else:
            new_vocab.append(vocab[i])
            i += 1

    return new_vocab

def learn_bpe(corpus, num_merges=3):
    vocab = list(corpus)

    merges = []

    for _ in range(num_merges):
        pair_frequencies = get_pair_frequencies(vocab)

        if not pair_frequencies:
            break

        most_frequent = max(
            pair_frequencies,
            key=pair_frequencies.get # type: ignore
        ) # type: ignore

        merges.append(most_frequent)
        print(f"Merging the following into one token: {most_frequent}. It appears {pair_frequencies[most_frequent]} times.")
        vocab = merge_pair(vocab, most_frequent)

    return (vocab, merges)

def apply_bpe(tokens, merges):
    tokens = list(tokens)
    for pair in merges:
        new_tokens = []
        i = 0

        while i < len(tokens):
            if i < len(tokens) - 1 and (tokens[i], tokens[i + 1]) == pair:
                new_tokens.append(tokens[i] + "|" + tokens[i + 1])
                i += 2
            else:
                new_tokens.append(tokens[i])
                i += 1

        tokens = new_tokens

    return tokens

if __name__ == "__main__":
    # dataset_title = "compiled_dataset@2026-11-23"
    dataset_title = input("Enter the dataset title: ")
    #dataset_title = "testing_dataset"
    data_prefix = PROJECT_ROOT / "training_data" / dataset_title
    total_merges = int(input("Enter the total number of merges: "))

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    train = open(data_prefix / "train.txt", 'r').read()
    test = open(data_prefix / "train.txt", 'r').read()

    object_strings = (train + test).split(';')

    print(len(object_strings))
    #print(condensed)

    vocab, merges = learn_bpe(object_strings, total_merges)

    final_tokens = apply_bpe(object_strings, merges)
    average_token_length = sum([sum([1 for char in token if char == '|']) for token in set(vocab)]) / len(set(vocab))
    highest_token_length = max([sum([1 for char in token if char == '|']) for token in set(vocab)])
    #print(f"Final tokens: {final_tokens}")
    print(f"Initial token count: {len(object_strings)}")
    print(f"Final token count: {len(final_tokens)}")
    print(f"Number of merges: {len(merges)}")
    print(f"Vocabulary size: {len(set(vocab))}")
    print(f"Average token length = {average_token_length}")
    print(f"Highest token length = {highest_token_length}")

    with open(data_prefix / f"train_bpe_{total_merges}.txt", 'w') as f:
        f.write(";".join(apply_bpe(train.split(';'), merges)))
    with open(data_prefix / f"validation_bpe_{total_merges}.txt", 'w') as f:
        f.write(";".join(apply_bpe(test.split(';'), merges)))
    print("BPE encoding complete.")