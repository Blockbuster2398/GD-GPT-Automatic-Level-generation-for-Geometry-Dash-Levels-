import sys
import datetime
import random
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

def get_pair_frequencies(vocab):
    pairs = Counter()

    for tokens in vocab.values():
        for i in range(len(tokens) - 1):
            pair = (tokens[i], tokens[i + 1])
            pairs[pair] += 1

    return pairs

def merge_pair(vocab, pair):
    new_vocab = {}

    for word, tokens in vocab.items():
        new_tokens = []
        i = 0

        while i < len(tokens):
            if i < len(tokens) - 1 and (tokens[i], tokens[i + 1]) == pair:
                new_tokens.append(tokens[i] + tokens[i + 1])
                i += 2
            else:
                new_tokens.append(tokens[i])
                i += 1

        new_vocab[word] = new_tokens

    return new_vocab

def learn_bpe(corpus, num_merges=3):
    vocab = {
        word: list(word)
        for word in corpus.split()
    }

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
        print(f"Merging the following into one token: {most_frequent}")
        vocab = merge_pair(vocab, most_frequent)

    return merges

def apply_bpe(word, merges):
    tokens = list(word)

    for pair in merges:
        new_tokens = []
        i = 0

        while i < len(tokens):
            if i < len(tokens) - 1 and (tokens[i], tokens[i + 1]) == pair:
                new_tokens.append(tokens[i] + tokens[i + 1])
                i += 2
            else:
                new_tokens.append(tokens[i])
                i += 1

        tokens = new_tokens

    return tokens

if __name__ == "__main__":
    dataset_title = "testing_dataset"
    # dataset_title = "compiled_dataset@2026-11-23"
    data_prefix = PROJECT_ROOT / "training_data" / dataset_title

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    train = open(data_prefix / "train.txt", 'r')
    test = open(data_prefix / "train.txt", 'r')

    object_string = (train.read() + test.read()).split(';')

    print(len(object_string))
    condensed = "".join([s[0] for s in object_string])
    print(condensed)

    bpe_merges = learn_bpe(condensed, 50)
    print(bpe_merges)
