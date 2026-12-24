"""The model that the searches read a query with to go by its meaning: getting it onto
a server, and loading it. Both are optional. Without them the search goes by words."""

from __future__ import annotations

import hashlib
import shutil
import time
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

_ANSWER_SECONDS = 60
# Seconds to wait before each new try. The host turns some requests away when many come
# from one network.
_PAUSES = (3, 15)


class ModelError(Exception):
    """The model can't be fetched or used. Its message is for whoever runs the server."""


@dataclass(frozen=True)
class Model:
    """A model as one revision of its repository has it."""

    repository: str
    revision: str
    # path in the repository -> SHA-256 of the file
    files: Mapping[str, str]


# Apache-2.0, see LICENSES.md. Another model or revision needs entry vectors to match:
# scripts/build_vectors.py makes them.
SEARCH_MODEL = Model(
    repository="MongoDB/mdbr-leaf-ir",
    revision="4262131b32c3182bd06e67e92ae69d7bd66e0c5c",
    files={
        "tokenizer.json": ("da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0"),
        "onnx/model_quantized.onnx": (
            "8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718"
        ),
        "onnx/model_quantized.onnx_data": (
            "e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b"
        ),
    },
)


def fetch(model: Model, folder: Path) -> None:
    """Download what ``folder`` lacks of the model. A file that isn't the pinned one
    never gets its place there."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        missing = [path for path in model.files if not _is_there(model, path, folder)]
    except OSError as error:
        raise ModelError(f"Can't keep the model in {folder}: {error}.") from error
    for path in missing:
        sha256 = model.files[path]
        target = folder / Path(path).name
        part = target.with_name(f"{target.name}.part")
        try:
            _download(
                f"https://huggingface.co/{model.repository}/resolve/{model.revision}/{path}", part
            )
            if _sha256(part) != sha256:
                raise ModelError(f"What came for {path} isn't the pinned file. Nothing was kept.")
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)


def _is_there(model: Model, path: str, folder: Path) -> bool:
    file = folder / Path(path).name
    return file.is_file() and _sha256(file) == model.files[path]


def _download(url: str, target: Path) -> None:
    for pause in (*_PAUSES, None):
        try:
            with (
                urllib.request.urlopen(url, timeout=_ANSWER_SECONDS) as answer,  # nosec B310  # https
                target.open("wb") as file,
            ):
                shutil.copyfileobj(answer, file)
        except (OSError, HTTPException) as error:
            if pause is None:
                raise ModelError(f"Can't download {url}: {error}. Try again later.") from error
            time.sleep(pause)
        else:
            return


def check_extra() -> None:
    """Refuse where the packages that run the model are missing."""
    try:
        import glitnir_mcp.meaning  # noqa: F401
    except ImportError as error:
        raise ModelError(f"the `meaning` extra isn't installed ({error})") from error


def load(folder: Path) -> Meaning:
    """The search by meaning, ready to use."""
    check_extra()
    from glitnir_mcp.meaning import Meaning, encoder

    for path in SEARCH_MODEL.files:
        file = folder / Path(path).name
        try:
            if not file.is_file():
                raise ModelError(f"there is no {file}. Get it with --fetch-model")
            if not _is_there(SEARCH_MODEL, path, folder):
                raise ModelError(f"{file} is damaged. Get it again with --fetch-model")
        except OSError as error:
            raise ModelError(f"the model can't be read ({error})") from error
    try:
        meaning = Meaning(encoder(folder))
        meaning.nearness("goblin")
    except Exception as error:
        raise ModelError(f"the model doesn't work here ({error})") from error
    return meaning


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


__all__ = ["SEARCH_MODEL", "Model", "ModelError", "check_extra", "fetch", "load"]
