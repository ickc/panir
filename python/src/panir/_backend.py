"""Select a whole-document codec. No backend state lives on a Python node."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from importlib import import_module
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from ._core import Node
    from ._types import Pandoc

Backend = Literal["auto", "python", "rust"]
_choice: ContextVar[Backend | None] = ContextVar("panir_backend", default=None)


class _Codec(Protocol):
    def loads(self, data: bytes) -> Pandoc | None: ...
    def dumps(self, doc: Node) -> str | None: ...


@cache
def _rust() -> _Codec | None:
    # Defer importing the optional binary until a document needs it. Missing
    # dependencies of an installed extension must still report their errors.
    from . import NodeDict, __version__, _types

    try:
        module = import_module("_panir_rust")
    except ModuleNotFoundError as e:
        if e.name != "_panir_rust":
            raise
        return None

    # Cargo uses SemVer, Python uses PEP 440 (scripts/version.py).
    version = module.version.replace("-alpha.", "a").replace("-beta.", "b").replace("-rc.", "rc")
    if version != __version__ or module.schema_id != _types._SCHEMA_ID:
        raise ImportError(
            f"panir-rust {version} does not match panir {__version__} and its AST schema. "
            f"Install panir-rust=={__version__} built from the same schema "
            "or set PANIR_BACKEND=python."
        )
    return module.Codec(_types, NodeDict)


def _check(name: str) -> None:
    if name not in ("auto", "python", "rust"):
        raise ValueError(f"expected backend 'auto', 'python' or 'rust', got {name!r}")


def codec() -> _Codec | None:
    """The extension's codec, or None for Python."""
    name = _choice.get()
    if name is None:
        name = os.environ.get("PANIR_BACKEND", "auto")
        _check(name)
    if name == "python":
        return None
    native = _rust()
    if native is None and name == "rust":
        raise ImportError("The Rust backend needs panir-rust. Install 'panir[rust]'.")
    return native


def active_backend() -> Literal["python", "rust"]:
    """The selected JSON codec, resolving 'auto' to the installed implementation."""
    return "python" if codec() is None else "rust"


@contextmanager
def backend(name: Backend) -> Iterator[None]:
    """Select a JSON codec for this context. Overrides PANIR_BACKEND.

    'auto' (the default) uses Rust when installed. 'rust' requires it.
    The same Python nodes and filters work with either codec.
    """
    _check(name)
    token = _choice.set(name)
    try:
        active_backend()  # report an unavailable backend on entry
        yield
    finally:
        _choice.reset(token)
