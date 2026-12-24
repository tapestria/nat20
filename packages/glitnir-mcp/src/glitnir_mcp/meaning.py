"""How near each SRD entry is to what a query means.

Two models that agree on what their numbers mean share the work. A large one read the
entries ahead of time, and ``entry_vectors.npz`` keeps what it made of them. A small one
reads each query. Needs the ``meaning`` extra."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from tokenizers import Tokenizer

from glitnir_mcp import srd
from glitnir_mcp.handling import handling
from glitnir_mcp.search import Homebrew
from glitnir_mcp.srd import Category

# It reports its use to Microsoft unless this is set before it is loaded.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime

VECTORS = Path(__file__).with_name("entry_vectors.npz")
# Both models put the most telling numbers first, so the rest can go.
SIZE = 256
# What both models expect before a query. The entries go without.
_ASK = "Represent this sentence for searching relevant passages: "

# As much of a text as the model reads.
_MOST_TOKENS = 512
# How many entries of campaigns to keep the vectors of. A monster's are about 4 KB.
_MOST_HOMEBREW = 2000

type Vectors = NDArray[np.float32]


def passages(category: Category, slug: str, name: str) -> list[str]:
    """What is encoded of an entry: all of it, then each of its lines under its name, and
    last how a weapon or armor handles."""
    text = srd.full_text(category, slug).partition("\n")[2]
    return _passages(f"{name} ({category})", text, handling(category, slug))


def homebrew_passages(entry: Homebrew) -> list[str]:
    """The same of an entry of a campaign's own."""
    return _passages(f"{entry.name} ({entry.category})", entry.text, entry.handling)


def _passages(title: str, text: str, handling: str) -> list[str]:
    lines = text.split("\n")
    return [
        "\n".join([title, *lines]),
        *(f"{title}: {line}" for line in [*lines, handling] if len(line) > 3),
    ]


def fingerprints() -> list[int]:
    """A number for each entry that changes with its passages."""
    return [
        int.from_bytes(hashlib.sha256("\0".join(passages(*entry)).encode()).digest()[:8])
        for entry in srd.index()
    ]


def encoder(folder: Path) -> Callable[[str], Vectors]:
    """The small model in ``folder``: a text to its numbers."""
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json")).compile()
    onnxruntime.set_default_logger_severity(3)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    # It would keep the memory of the longest query.
    options.enable_cpu_mem_arena = False
    session = onnxruntime.InferenceSession(
        str(folder / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
    )

    def encode(text: str) -> Vectors:
        tokens = tokenizer.encode(text, padding=None, truncation=None).ids
        if len(tokens) > _MOST_TOKENS:
            tokens = [*tokens[: _MOST_TOKENS - 1], tokens[-1]]
        ids = np.array([tokens], dtype=np.int64)
        fed = {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "token_type_ids": np.zeros_like(ids),
        }
        vector: Vectors = session.run(["sentence_embedding"], fed)[0][0, :SIZE]
        return vector

    return encode


class Meaning:
    """The entries' vectors, and a way to read a query. Calls from several threads are fine."""

    def __init__(self, encode: Callable[[str], Vectors]) -> None:
        self._encode = encode
        with np.load(VECTORS) as saved:
            if saved["fingerprints"].tolist() != fingerprints():
                raise ValueError("entry_vectors.npz was made for other rules text")
            self._whole = _units(saved["whole"])
            self._lines = _units(saved["lines"])
            counts = saved["line_counts"]
        self._first_lines = np.cumsum(counts) - counts
        # The vectors of homebrew, by a hash of what was encoded. Made again after a start.
        self._homebrew: dict[bytes, NDArray[np.int8]] = {}

    def unread(self, homebrew: Sequence[Homebrew]) -> list[Homebrew]:
        """Those that ``read`` still has to encode."""
        return [entry for entry in homebrew if _mark(entry) not in self._homebrew]

    def read(self, entry: Homebrew) -> NDArray[np.int8]:
        """The vectors of an entry of a campaign's own, kept for the next search. The small
        model makes them. It places an entry about where the large one would."""
        # A search that came at the same time may have had it read since.
        known = self._homebrew.get(_mark(entry))
        if known is not None:
            return known
        rows = np.stack([self._encode(text) for text in homebrew_passages(entry)])
        kept: NDArray[np.int8] = np.round(_units(rows) * 127).astype(np.int8)
        self._homebrew[_mark(entry)] = kept
        for oldest in list(self._homebrew)[:-_MOST_HOMEBREW]:
            self._homebrew.pop(oldest, None)
        return kept

    def nearness(self, query: str, homebrew: Sequence[Homebrew] = ()) -> list[float]:
        """For each entry of ``srd.index()`` and then of ``homebrew``, how near it is as a
        whole and in its best line: 2 at the most."""
        vector = self._encode(_ASK + query)
        vector = vector / np.linalg.norm(vector)
        # Not `@`: it would spread this over every core, and on a busy server that is slower.
        lines, whole = np.vecdot(self._lines, vector), np.vecdot(self._whole, vector)
        nearness: list[float] = (whole + np.maximum.reduceat(lines, self._first_lines)).tolist()
        for entry in homebrew:
            own = np.vecdot(_units(self.read(entry)), vector)
            nearness.append(float(own[0] + own[1:].max()))
        return nearness


@lru_cache(maxsize=_MOST_HOMEBREW)
def _mark(entry: Homebrew) -> bytes:
    return hashlib.sha256("\0".join(homebrew_passages(entry)).encode()).digest()


def _units(rows: NDArray[np.int8] | Vectors) -> Vectors:
    floats = rows.astype(np.float32)
    units: Vectors = floats / np.linalg.norm(floats, axis=1, keepdims=True)
    return units


__all__ = ["SIZE", "VECTORS", "Meaning", "Vectors", "encoder", "fingerprints", "passages"]
