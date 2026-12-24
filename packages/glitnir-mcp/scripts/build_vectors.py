"""Rebuild ``entry_vectors.npz``, which the searches compare a query's meaning with.

    make vectors

Run it when an entry's text changed: a test names the ones that did. Only those are
encoded and the rest is kept, so a small change takes seconds. Everything takes about ten
minutes. The model is a 436 MB download that is kept for the next time.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

from glitnir_mcp import srd
from glitnir_mcp.meaning import SIZE, VECTORS, Vectors, fingerprints, passages
from glitnir_mcp.search_model import Model, fetch

# The large model that SEARCH_MODEL was trained to agree with. Apache-2.0.
ENTRY_MODEL = Model(
    repository="Snowflake/snowflake-arctic-embed-m-v1.5",
    revision="e58a8f756156a1293d763f17e3aae643474e9b8a",
    files={
        "tokenizer.json": ("91f1def9b9391fdabe028cd3f3fcc4efd34e5d1f08c3bf2de513ebb5911a1854"),
        "onnx/model.onnx": "bc6f7662487a0796e6f86229c8e5c3ab2f7059e08e0bb2f524125273f72171c4",
    },
)
MOST_TOKENS = 512
AT_ONCE = 16


def encode(folder: Path, texts: list[str]) -> Vectors:
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json")).compile()
    session = onnxruntime.InferenceSession(
        str(folder / "model.onnx"), providers=["CPUExecutionProvider"]
    )
    tokens = [tokenizer.encode(text, padding=None, truncation=None).ids for text in texts]
    tokens = [t if len(t) <= MOST_TOKENS else [*t[: MOST_TOKENS - 1], t[-1]] for t in tokens]
    # Texts of a length go together, so that little of a batch is padding.
    order = sorted(range(len(texts)), key=lambda number: len(tokens[number]))
    vectors = np.zeros((len(texts), SIZE), np.float32)
    for start in range(0, len(order), AT_ONCE):
        batch = order[start : start + AT_ONCE]
        ids = np.zeros((len(batch), len(tokens[batch[-1]])), np.int64)
        mask = np.zeros_like(ids)
        for row, number in enumerate(batch):
            ids[row, : len(tokens[number])] = tokens[number]
            mask[row, : len(tokens[number])] = 1
        hidden = session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        # The first token stands for the whole text.
        vectors[batch] = hidden[:, 0, :SIZE]
        print(f"\r{start + len(batch)} of {len(texts)} texts", end="", flush=True)
    print()
    return vectors


def in_bytes(vectors: Vectors) -> np.ndarray:
    largest = np.abs(vectors).max(axis=1, keepdims=True)
    return np.round(vectors / largest * 127).astype(np.int8)


def kept() -> dict[int, np.ndarray]:
    """The rows of each entry in the file as it is, by the entry's fingerprint."""
    if not VECTORS.exists():
        return {}
    with np.load(VECTORS) as saved:
        lines = np.split(saved["lines"], np.cumsum(saved["line_counts"])[:-1])
        return {
            mark: np.vstack([whole, rows])
            for mark, whole, rows in zip(
                saved["fingerprints"].tolist(), saved["whole"], lines, strict=True
            )
        }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--all", action="store_true", help="encode every entry again")
    parser.add_argument(
        "--model-dir", type=Path, default=Path.home() / ".cache" / "glitnir-mcp" / "entry-model"
    )
    args = parser.parse_args()
    marks = fingerprints()
    rows = {} if args.all else kept()
    texts = {
        mark: passages(*entry)
        for mark, entry in zip(marks, srd.index(), strict=True)
        if mark not in rows
    }
    print(f"{len(texts)} of {len(marks)} entries to encode")
    if texts:
        fetch(ENTRY_MODEL, args.model_dir)
        made = in_bytes(encode(args.model_dir, [t for each in texts.values() for t in each]))
        ends = np.cumsum([len(each) for each in texts.values()])[:-1]
        rows |= zip(texts, np.split(made, ends), strict=True)
    np.savez(
        VECTORS,
        fingerprints=np.array(marks, np.uint64),
        whole=np.array([rows[mark][0] for mark in marks]),
        lines=np.vstack([rows[mark][1:] for mark in marks]),
        line_counts=np.array([len(rows[mark]) - 1 for mark in marks]),
    )


if __name__ == "__main__":
    main()
