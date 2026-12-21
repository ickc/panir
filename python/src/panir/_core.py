"""The generic part of the AST: everything that isn't a declaration.

``_types.py`` is generated from the schema and only declares classes: their
fields, as annotations; how they are encoded; their constructors'
signatures. This module reads those declarations (``finalize``) and does the
rest the same way for every class:

- checks every value put into a node, a list or a map of the AST, and says
  where it went wrong (``ASTTypeError``);
- decodes and encodes pandoc's JSON, saying where the JSON is wrong
  (``ASTDecodeError``);
- equality, ``repr`` (constructor syntax, ``eval``-able), copying, pickling.

Nothing here knows a pandoc type by name.
"""

from __future__ import annotations

import enum
import functools
import inspect
import math
import re
import sys
import types
import typing
from collections.abc import Callable, Iterable, Mapping
from operator import length_hint
from typing import TYPE_CHECKING, Any, ClassVar, Generic, ParamSpec, Self, TypeVar, overload

if TYPE_CHECKING:
    from .filter import Filter

__all__ = [
    "ASTDecodeError",
    "ASTDepthError",
    "ASTError",
    "ASTTypeError",
    "Attributes",
    "Enum",
    "Field",
    "Node",
    "NodeDict",
    "NodeList",
    "finalize",
]

_T = TypeVar("_T")
_P = ParamSpec("_P")
_In = TypeVar("_In")
_Get = TypeVar("_Get")
_Set = TypeVar("_Set", contravariant=True)
_D = TypeVar("_D")
_NO_DEFAULT: Any = object()  # (a default that isn't one)


class Field(Generic[_Get, _Set]):
    """A node's field, as type checkers see it (the generated declarations):
    read, a ``_Get``; set from a ``_Set``, which converts to one (a string
    where inlines go, an enum's name, ...). At run time a field is a slot,
    and ``Node.__setattr__`` converts."""

    if TYPE_CHECKING:

        @overload
        def __get__(self, obj: None, owner: Any) -> Field[_Get, _Set]: ...
        @overload
        def __get__(self, obj: object, owner: Any) -> _Get: ...
        def __get__(self, obj: Any, owner: Any) -> Any: ...
        def __set__(self, obj: object, value: _Set) -> None: ...


# -- errors ------------------------------------------------------------------


class ASTError(Exception):
    """A value that doesn't fit pandoc's AST.

    ``where`` says where, as in ``Para.content[3]`` or, for JSON,
    ``blocks[0].content[3]``; ``expected`` and ``got`` say what.
    """

    def __init__(self, where: str, expected: str, got: str) -> None:
        self.where, self.expected, self.got = where, expected, got
        super().__init__(
            f"{where}: expected {expected}, got {got}"
            if where
            else f"expected {expected}, got {got}"
        )

    def __reduce__(self) -> tuple:  # the default would call __init__ with the message alone
        return (type(self), (self.where, self.expected, self.got))


class ASTTypeError(ASTError, TypeError):
    """A Python value put where the AST doesn't allow it."""


class ASTDecodeError(ASTError, ValueError):
    """JSON that isn't a pandoc document (or node) of this API version.

    ``path`` is the offending value's position in field names and indices,
    e.g. ``("blocks", 0, "content", 3)``.
    """

    def __init__(self, path: tuple, expected: str, got: str) -> None:
        self.path = path
        super().__init__(format_path(path), expected, got)

    def __reduce__(self) -> tuple:
        return (type(self), (self.path, self.expected, self.got))


class ASTDepthError(ASTError, RecursionError):
    """A document nested deeper than Python's recursion limit lets panir go
    (``sys.setrecursionlimit`` raises it): ``where`` is what it was doing."""


def _limit() -> str:
    return (
        f"one nested deeper than Python's recursion limit lets it go "
        f"({sys.getrecursionlimit():,}; sys.setrecursionlimit raises it)"
    )


def fn_name(fn: Any) -> str:
    """A filter function's name for messages (a callable object has no
    ``__qualname__``)."""
    return getattr(fn, "__qualname__", None) or repr(fn)


def too_deep(what: str) -> Callable[[Callable[_P, _T]], Callable[_P, _T]]:
    """For panir's entry points: a ``RecursionError`` in what it does is
    ``ASTDecodeError`` when it reads (``what`` is "read"), ``ASTDepthError``
    otherwise; its notes (a walk's: which filter function, where) are kept.
    When a filter function was running, the message names the other cause
    too: a function that calls itself without end."""

    def wrap(fn: Callable[_P, _T]) -> Callable[_P, _T]:
        @functools.wraps(fn)
        def checked(*args: _P.args, **kwargs: _P.kwargs) -> _T:
            try:
                return fn(*args, **kwargs)
            except RecursionError as e:
                if isinstance(e, ASTError):  # (an inner entry point's)
                    raise
                wanted = "a document nested less deeply"
                if getattr(e, "_panir_noted", False):
                    wanted += ", or a filter function that doesn't call itself without end"
                error: ASTError = (
                    ASTDecodeError((), "JSON nested less deeply", _limit())
                    if what == "read"
                    else ASTDepthError(what, wanted, _limit())
                )
                for note in getattr(e, "__notes__", ()):
                    error.add_note(note)
                raise error from None  # (not a thousand frames of traceback)

        return checked

    return wrap


def format_path(path: Iterable) -> str:
    out = ""
    for p in path:
        if isinstance(p, int):
            out += f"[{p}]"
        elif p.isidentifier() or not out:
            out += f".{p}" if out else p
        else:
            out += f"[{p!r}]"
    return out


class _Bad(Exception):
    """Raised while decoding; the path is collected on the way up."""

    def __init__(self, expected: str, got: Any, got_text: str | None = None) -> None:
        self.expected, self.got, self.path = expected, got, []
        self.got_text = got_text


def _describe(value: Any) -> str:
    """How a value is named in error messages."""
    if isinstance(value, Node):
        kind = _sum_of(type(value))
        if kind is not None and kind.__name__ != type(value).__name__:
            name = kind.__name__.removesuffix("Base")
            return f"{type(value).__name__} ({_article(name)} {name})"
        return type(value).__name__
    if isinstance(value, Enum):
        return repr(value)
    text = repr(value)
    if len(text) > 60:
        text = text[:57] + "..."
    return f"{type(value).__name__} {text}" if not isinstance(value, (list, dict)) else text


def _article(word: str) -> str:
    return "an" if word[0] in "AEIOU" else "a"


def _describe_json(j: Any) -> str:
    if isinstance(j, dict) and isinstance(j.get("t"), str):
        tag = j["t"]
        owner = _TAG_OWNER.get(tag)
        if owner is not None:
            return f"{tag} ({_article(owner)} {owner})"
        return f'"t": {tag!r} (no such constructor)'
    if j is None:
        return "null"
    if isinstance(j, bool):
        return "true" if j else "false"
    text = repr(j)
    return text if len(text) <= 60 else text[:57] + "..."


# -- the base classes ----------------------------------------------------------


class Node:
    """A value of one of pandoc's AST types.

    Fields are checked when set; lists and maps in fields are ``NodeList`` /
    ``NodeDict``, which check what goes into them.
    """

    __slots__ = ()
    __match_args__: ClassVar[tuple[str, ...]] = ()

    # set by the generated declarations
    _encoding: ClassVar[str | None] = None
    _variadic: ClassVar[str | None] = None
    _flatten: ClassVar[tuple[str, ...]] = ()
    _positional: ClassVar[tuple[str, ...]] = ()
    _defaults: ClassVar[dict[str, Any]] = {}
    _keys: ClassVar[dict[str, str]] = {}
    _parts: ClassVar[dict[str, str]] = {}
    _plan: ClassVar[tuple | None] = None  # (init's)
    # set by finalize
    _fields: ClassVar[tuple[str, ...]] = ()
    _specs: ClassVar[dict[str, _Spec]] = {}
    _setters: ClassVar[tuple[Any, ...]] = ()
    _spec_list: ClassVar[list[_Spec]] = []
    _tag: ClassVar[str] = ""

    def __init__(self) -> None:
        # a constructor with fields has its own __init__ (generated); what
        # comes here is one without (Space), or a type's own class (Inline)
        if type(self)._encoding is None:
            name = type(self).__name__
            raise TypeError(f"{name} is a type, not a constructor: make one of its subclasses")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__}.{name}: a node's fields can't be deleted")

    def __setattr__(self, name: str, value: Any) -> None:
        spec = type(self)._specs.get(name)
        if spec is None:
            whole = type(self)._parts.get(name)
            if whole is not None:  # el.identifier = ..., as in pandoc's Lua
                setattr(getattr(self, whole), name, value)
                return
            if isinstance(getattr(type(self), name, None), property):  # (a document's version)
                object.__setattr__(self, name, value)
                return
            fields = ", ".join(type(self)._fields) or "none"
            raise AttributeError(
                f"{type(self).__name__} has no field {name!r} (its fields: {fields})"
            )
        object.__setattr__(self, name, spec.coerce(value))

    def __getattr__(self, name: str) -> Any:
        # (only for what isn't a field: a flattened product's field, read
        # through the node, as in pandoc's Lua: el.identifier, el.url)
        whole = type(self)._parts.get(name)
        if whole is None:
            raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
        return getattr(getattr(self, whole), name)

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return _equal(self, other)

    __hash__ = None  # type: ignore[assignment]  # mutable

    @too_deep("repr")
    def __repr__(self) -> str:
        """Constructor syntax, omitting defaults: ``Header(1, Str('Hi'))``."""
        return self._repr()

    def _repr(self) -> str:
        cls = type(self)
        args = [getattr(self, f) for f in cls._positional]
        while (
            args
            and cls._positional[len(args) - 1] in cls._defaults
            and args[-1] == cls._default_of(cls, cls._positional[len(args) - 1])
        ):
            args.pop()
        out = [_repr(v) for v in args]
        if cls._variadic is not None:
            out += [_repr(x) for x in getattr(self, cls._variadic)]
        for f in cls._fields:
            if f in cls._positional or f == cls._variadic:
                continue
            value = getattr(self, f)
            if f in cls._flatten:
                inner = type(value)
                for g in inner._fields:
                    v = getattr(value, g)
                    if g not in inner._defaults or v != cls._default_of(inner, g):
                        out.append(f"{g}={_repr(v)}")
            elif f not in cls._defaults or value != cls._default_of(cls, f):
                out.append(f"{f}={_repr(value)}")
        return f"{cls.__name__}({', '.join(out)})"

    @staticmethod
    def _default_of(owner: type[Node], field: str) -> Any:
        return owner._specs[field].decode(owner._defaults[field])

    @too_deep("pickle")
    def __reduce__(self) -> tuple:
        # as pandoc's JSON, read back as loads reads it (checked): faster
        # than field by field, and as deep as reading goes
        from ._fast import node_text

        text = node_text(self)
        if text is None:  # (a subclass's node, a number that isn't finite)
            values = tuple(getattr(self, f) for f in self._fields)
            return (_restore, (type(self), values, getattr(self, "_api_version", None)))
        return (_from_text, (type(self), text))

    def __copy__(self) -> Node:
        new = _make(type(self), [getattr(self, f) for f in self._fields])
        keep_version(new, self)
        return new

    @too_deep("copy")
    def __deepcopy__(self, memo: dict) -> Self:
        from ._fast import clone  # (it reads this module's declarations)

        return clone(self)  # type: ignore[return-value]

    def walk(self, filter: Filter, format: str | None = None, **kwargs: Any) -> Self:
        """Apply a filter to what is in this node (in place), as pandoc's
        Lua ``el:walk{...}``: not to the node itself, unless it is a
        document. Returns the node (a document: what its ``Pandoc`` function
        returned, if anything)."""
        return filter(self, format, **kwargs)

    @too_deep("to_json")
    def to_json(self) -> Any:
        """This value as pandoc's JSON (lists, dicts, str, ...; for json.dumps)."""
        return self._to_json()

    def _to_json(self) -> Any:
        try:
            return _SPEC_OF[_sum_of(type(self)) or type(self)].encode(self)
        except _Bad as e:
            raise ASTTypeError(
                type(self).__name__ + format_path_suffix(e.path), e.expected, _describe(e.got)
            ) from None

    @classmethod
    @too_deep("read")
    def from_json(cls, j: Any) -> Self:
        """A value of this type (or constructor) from pandoc's JSON."""
        spec = _SPEC_OF.get(_sum_of(cls) or cls)
        if spec is None:
            raise TypeError(f"{cls.__name__} is not a pandoc type")
        value = _decode(spec, j)
        if not isinstance(value, cls):
            raise ASTDecodeError((), cls.__name__, _describe(value))
        return value


def _repr(v: Any) -> str:
    """``repr(v)``, the nodes in it by ``Node._repr``."""
    if isinstance(v, Node):
        return v._repr()
    if isinstance(v, list):
        return "[" + ", ".join([_repr(x) for x in v]) + "]"
    if type(v) is tuple:
        inner = [_repr(x) for x in v]
        return "(" + ", ".join(inner) + ("," if len(inner) == 1 else "") + ")"
    if isinstance(v, dict):
        return "{" + ", ".join([f"{k!r}: {_repr(x)}" for k, x in v.items()]) + "}"
    return repr(v)


_SURROGATE = re.compile("[\ud800-\udfff]")


def unwritable(node: Node) -> ASTTypeError | None:
    """The error for the first string in ``node`` that UTF-8 can't hold (a
    lone surrogate: ``Str("\\ud800")``), which says where; None if none.
    (Looked for only once writing failed.)"""
    todo: list = [(node, type(node).__name__)]
    while todo:
        x, where = todo.pop()
        if isinstance(x, str):
            if _SURROGATE.search(x):
                return ASTTypeError(where, "a str UTF-8 can hold (no lone surrogate)", repr(x))
        elif isinstance(x, Node):
            todo += [(getattr(x, f), f"{where}.{f}") for f in reversed(x._fields)]
        elif isinstance(x, (list, tuple)):
            todo += [(v, f"{where}[{i}]") for i, v in reversed(list(enumerate(x)))]
        elif isinstance(x, dict):
            for k, v in reversed(list(x.items())):
                todo += [(v, f"{where}[{k!r}]"), (k, f"{where} key")]
    return None


def _decode(spec: Any, j: Any) -> Any:
    try:
        return spec.decode(j)
    except _Bad as e:
        raise ASTDecodeError(
            tuple(reversed(e.path)), e.expected, e.got_text or _describe_json(e.got)
        ) from None


def _equal(a: Node, b: Node) -> bool:
    """Whether two nodes of one class are equal: their fields, and what is
    in them. Without recursion; as ``==`` of
    lists, an element is equal to itself (a NaN too)."""
    todo: list = [(a, b)]
    pop, push = todo.pop, todo.append
    while todo:
        x, y = pop()
        if x is y:
            continue
        tx = type(x)
        if tx is not type(y):
            if isinstance(x, Node) or isinstance(y, Node) or x != y:
                return False
            continue
        if isinstance(x, Node):
            for f in tx._fields:
                push((getattr(x, f), getattr(y, f)))
        elif isinstance(x, (list, tuple)):
            if len(x) != len(y):
                return False
            for pair in zip(x, y):
                push(pair)
        elif isinstance(x, dict):
            if x.keys() != y.keys():
                return False
            for k, v in x.items():
                push((v, y[k]))
        elif x != y:
            return False
    return True


def format_path_suffix(path: list) -> str:
    s = format_path(reversed(path))
    return s if s.startswith("[") or not s else "." + s


def _from_text(cls: type[Node], text: str) -> Node:
    from ._fast import loads

    return loads(text, cls)


def _restore(cls: type[Node], values: tuple, version: tuple[int, ...] | None = None) -> Node:
    node = object.__new__(cls)
    for f, v in zip(cls._fields, values):
        node.__setattr__(f, v)
    if version is not None:
        set_version(node, version)
    return node


# -- a document's pandoc-api-version ----------------------------------------------

_READS: tuple[tuple[int, ...], ...] = ()  # the versions read (set by finalize)


def readable(version: Any) -> bool:
    """Whether a ``pandoc-api-version`` (a list or tuple) is one panir reads."""
    return tuple(version[:2]) in _READS and all(type(n) is int for n in version)


def _versions() -> str:
    return " or ".join(".".join(map(str, v)) + ".*" for v in _READS)


def set_version(doc: Node, version: Any) -> None:
    if not isinstance(version, (tuple, list)) or not readable(version):
        raise ASTTypeError("Pandoc.api_version", _versions(), repr(version))
    object.__setattr__(doc, "_api_version", tuple(version))


def keep_version(new: Node, old: Node) -> None:
    """``new``, made of the document ``old``, has its version (a node has none)."""
    version = getattr(old, "_api_version", None)
    if version is not None:
        object.__setattr__(new, "_api_version", version)


def _make(cls: type[Node], values: list) -> Node:
    """A node from values already checked (or trusted)."""
    node = object.__new__(cls)
    for setter, v in zip(cls._setters, values):
        setter(node, v)
    return node


class Enum(enum.StrEnum):
    """A pandoc type whose constructors have no fields, e.g. ``MathType``."""

    def __repr__(self) -> str:
        return f"{type(self).__name__}.{self.name}"


class NodeList(list[_T], Generic[_T, _In]):
    """A list in the AST: checks what is put into it, and converts what
    converts (a ``_In``: a string where an inline goes, ...).

    Assigning a list to a field copies it into a new ``NodeList``: a field
    has its own list, which is in no other node.
    """

    __slots__ = ("_spec",)
    _spec: _ListSpec

    def __init__(self, spec: _ListSpec, items: Iterable = ()) -> None:
        self._spec = spec
        if items:
            coerce, label = spec.item.coerce, spec.label
            list.__init__(self, [coerce(x, label, i) for i, x in enumerate(items)])

    def _check(self, x: Any, i: int) -> Any:
        return self._spec.item.coerce(x, self._spec.label, i)

    def append(self, x: _In) -> None:  # type: ignore[override]
        list.append(self, self._check(x, len(self)))

    def insert(self, i: typing.SupportsIndex, x: _In) -> None:  # type: ignore[override]
        list.insert(self, i, self._check(x, int(i)))

    def extend(self, xs: Iterable[_In]) -> None:  # type: ignore[override]
        n = len(self)
        list.extend(self, [self._check(x, n + i) for i, x in enumerate(_items(xs))])

    def __iadd__(self, xs: Iterable[_In]) -> Self:  # type: ignore[override,misc]
        self.extend(xs)
        return self

    @overload
    def __setitem__(self, i: typing.SupportsIndex, x: _In) -> None: ...
    @overload
    def __setitem__(self, i: slice, x: Iterable[_In]) -> None: ...
    def __setitem__(self, i: Any, x: Any) -> None:  # type: ignore[override]
        if isinstance(i, slice):
            start = i.indices(len(self))[0]
            x = [self._check(v, start + k) for k, v in enumerate(_items(x))]
        else:
            x = self._check(x, i)
        list.__setitem__(self, i, x)

    def copy(self) -> Self:
        return _list(self._spec, self)  # type: ignore[return-value]

    def walk(self, filter: Filter, format: str | None = None, **kwargs: Any) -> Self:
        """Apply a filter to this list of nodes and what is in them (in
        place), as pandoc's Lua ``inlines:walk{...}``: its function for
        lists of inlines (or blocks) applies to this one too. Returns it."""
        return filter(self, format, **kwargs)

    def __reduce__(self) -> tuple:
        return (list, (list(self),))

    def __copy__(self) -> Self:
        return _list(self._spec, self)  # type: ignore[return-value]

    def __deepcopy__(self, memo: dict) -> Self:
        import copy

        return _list(self._spec, [copy.deepcopy(x, memo) for x in self])  # type: ignore[return-value]

    def __repr__(self) -> str:
        return list.__repr__(self)


class Attributes(NodeList[tuple[str, str], tuple[str, str]]):
    """An element's attributes: (key, value) pairs, in order, a key perhaps
    in two of them. Also by key, as pandoc's Lua (``el.attributes.key``):
    ``attrs["k"]`` is the value of the first pair with that key; setting it
    replaces that value, or adds a pair at the end; ``del`` removes that
    pair, ``pop("k", default)`` too and returns its value; ``"k" in
    attrs``. Given whole, a mapping is its pairs."""

    __slots__ = ()

    @overload
    def __getitem__(self, i: typing.SupportsIndex) -> tuple[str, str]: ...
    @overload
    def __getitem__(self, i: slice) -> list[tuple[str, str]]: ...
    @overload
    def __getitem__(self, i: str) -> str: ...
    def __getitem__(self, i: Any) -> Any:
        if isinstance(i, str):
            for k, v in self:
                if k == i:
                    return v
            raise KeyError(i)
        return list.__getitem__(self, i)

    def get(self, key: str, default: Any = None) -> Any:
        """The value of the first pair with ``key``, else ``default``."""
        for k, v in self:
            if k == key:
                return v
        return default

    @overload
    def __setitem__(self, i: typing.SupportsIndex, x: tuple[str, str]) -> None: ...
    @overload
    def __setitem__(self, i: slice, x: Iterable[tuple[str, str]]) -> None: ...
    @overload
    def __setitem__(self, i: str, x: str) -> None: ...
    def __setitem__(self, i: Any, x: Any) -> None:
        if not isinstance(i, str):
            NodeList.__setitem__(self, i, x)
            return
        for n, (k, _) in enumerate(self):
            if k == i:
                list.__setitem__(self, n, self._check((i, x), n))
                return
        self.append((i, x))

    def __delitem__(self, i: Any) -> None:
        if not isinstance(i, str):
            list.__delitem__(self, i)
            return
        for n, (k, _) in enumerate(self):
            if k == i:
                list.__delitem__(self, n)
                return
        raise KeyError(i)

    @overload
    def pop(self, i: typing.SupportsIndex = -1, /) -> tuple[str, str]: ...
    @overload
    def pop(self, i: str, /) -> str: ...
    @overload
    def pop(self, i: str, default: _D, /) -> str | _D: ...
    def pop(self, i: Any = -1, default: Any = _NO_DEFAULT, /) -> Any:  # type: ignore[override]
        """By key, as ``dict.pop``: remove the first pair with ``key`` and
        return its value, else ``default`` (``KeyError`` without one). By
        index, as ``list.pop``."""
        if not isinstance(i, str):
            return list.pop(self, i)
        for n, (k, v) in enumerate(self):
            if k == i:
                list.__delitem__(self, n)
                return v
        if default is _NO_DEFAULT:
            raise KeyError(i)
        return default

    def __contains__(self, x: object) -> bool:
        if isinstance(x, str):
            return any(k == x for k, _ in self)
        return list.__contains__(self, x)


def _items(xs: Any) -> Iterable:
    if isinstance(xs, (str, bytes, Node, Mapping)):
        raise TypeError(f"expected a list, got {_describe(xs)}")
    return xs


def _list(spec: _ListSpec, items: Iterable) -> NodeList:
    """A NodeList of values already checked."""
    lst = spec.cls.__new__(spec.cls)
    lst._spec = spec
    list.__init__(lst, items)
    return lst


class NodeDict(dict[str, _T], Generic[_T, _In]):
    """A map in the AST (metadata): checks what is put into it, and
    converts what converts (a ``_In``: ``doc.meta["draft"] = True``)."""

    __slots__ = ("_spec",)
    _spec: _MapSpec

    def __init__(self, spec: _MapSpec, items: Mapping | Iterable = ()) -> None:
        self._spec = spec
        dict.__init__(self)
        self.update(items)

    def __setitem__(self, k: str, v: _In) -> None:  # type: ignore[override]
        if not isinstance(k, str):
            raise ASTTypeError(f"{self._spec.label} key", "a str", _describe(k))
        dict.__setitem__(self, k, self._spec.value.coerce(v, self._spec.label, k))

    def update(self, *args: Any, **kwargs: Any) -> None:  # type: ignore[override]
        for k, v in dict(*args, **kwargs).items():
            self[k] = v

    def __ior__(self, other: Any) -> NodeDict:  # type: ignore[override,misc]
        self.update(other)  # dict's own |= doesn't go through __setitem__
        return self

    def setdefault(self, k: str, v: _In = None) -> _T:  # type: ignore[override,assignment]
        if k not in self:
            self[k] = v
        return self[k]

    def copy(self) -> Self:
        return _dict(self._spec, self)  # type: ignore[return-value]

    def __reduce__(self) -> tuple:
        return (dict, (dict(self),))

    def __copy__(self) -> Self:
        return _dict(self._spec, self)  # type: ignore[return-value]

    def __deepcopy__(self, memo: dict) -> Self:  # type: ignore[override]
        import copy

        return _dict(self._spec, {k: copy.deepcopy(v, memo) for k, v in self.items()})  # type: ignore[return-value]

    def __repr__(self) -> str:
        return dict.__repr__(self)


def _dict(spec: _MapSpec, items: Mapping) -> NodeDict:
    d = NodeDict.__new__(NodeDict)
    d._spec = spec
    dict.update(d, items)
    return d


# -- specs: what a field may hold ---------------------------------------------
#
# Each has coerce (a Python value -> the checked value to store, or
# ASTTypeError), decode (JSON -> value, or _Bad) and encode (value -> JSON,
# or _Bad). ``label`` names the field in errors, e.g. "Para.content".


class _Spec:
    label = ""
    has_nodes = False

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        raise NotImplementedError

    def decode(self, j: Any) -> Any:
        raise NotImplementedError

    def encode(self, value: Any) -> Any:
        raise NotImplementedError

    def fail(self, label: str | None, key: Any, value: Any, hint: str = "") -> typing.NoReturn:
        where = label if label is not None else self.label
        if key is not None:
            where += f"[{key!r}]" if isinstance(key, str) else f"[{key}]"
        raise ASTTypeError(where, self.name(), _describe(value) + hint)

    def name(self) -> str:
        raise NotImplementedError

    def accepts_node_type(self, ty: type) -> bool:
        return False


# pandoc's Int is Haskell's, 64 bits: a bigger one can't be written for it.
_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1
_INT_HINT = " (pandoc's Int has 64 bits)"
# A Double that isn't finite has no JSON number: pandoc (aeson) writes these
# for it, and reads them.
_NOT_FINITE = {"+inf": math.inf, "-inf": -math.inf, None: math.nan}


class _PrimSpec(_Spec):
    NAMES = {str: "a str", int: "an int", float: "a float", bool: "a bool"}
    JSON = {str: "a string", int: "an integer", float: "a number", bool: "a boolean"}

    def __init__(self, ty: type, label: str) -> None:
        self.ty, self.label = ty, label

    def name(self) -> str:
        return self.NAMES[self.ty]

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        ty = self.ty
        if ty is float:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    return float(value)
                except OverflowError:
                    self.fail(label, key, value, " (too big for a float)")
        elif isinstance(value, ty) and not (ty is int and isinstance(value, bool)):
            if ty is int and not _INT_MIN <= value <= _INT_MAX:
                self.fail(label, key, value, _INT_HINT)
            return value
        self.fail(label, key, value)

    def decode(self, j: Any) -> Any:
        ty = self.ty
        if type(j) is ty:
            if ty is int and not _INT_MIN <= j <= _INT_MAX:
                raise _Bad(self.JSON[ty] + _INT_HINT, j)
            return j
        if ty is float:
            if type(j) is int:
                try:
                    return float(j)
                except OverflowError:
                    return math.inf if j > 0 else -math.inf  # as pandoc reads 1e999
            if j is None or type(j) is str:
                try:
                    return _NOT_FINITE[j]
                except KeyError:
                    pass
        raise _Bad(self.JSON[ty], j)

    def encode(self, value: Any) -> Any:
        ty = self.ty
        if type(value) is not ty:
            if isinstance(value, bool) or not isinstance(
                value, (int, float) if ty is float else ty
            ):
                raise _Bad(self.NAMES[ty], value)
            try:
                value = ty(value)  # a subclass's value, or an int for a float
            except OverflowError:
                raise _Bad(self.NAMES[ty], value) from None
        if ty is float:
            if not math.isfinite(value):
                return None if value != value else "+inf" if value > 0 else "-inf"
        elif ty is int and not _INT_MIN <= value <= _INT_MAX:
            raise _Bad(self.NAMES[ty] + _INT_HINT, value)
        return value


class _ListSpec(_Spec):
    def __init__(self, item: _Spec, label: str) -> None:
        self.item, self.label = item, label
        self.has_nodes = item.has_nodes
        # attributes ((str, str) pairs) can also be had by key
        pairs = isinstance(item, _TupleSpec) and all(
            isinstance(s, _PrimSpec) and s.ty is str for s in item.items
        )
        self.cls: type[NodeList] = Attributes if pairs and len(item.items) == 2 else NodeList  # type: ignore[assignment]

    def name(self) -> str:
        return f"a list of {self.item.name()}"

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        t = type(value)
        if t is tuple or t is list:  # (the usual: each element checked)
            return self.cls(self, value)
        if t is self.cls and value._spec is self:
            return _list(self, value)  # checked already; a copy: one list, one field
        if isinstance(value, Mapping) and isinstance(self.item, _TupleSpec):
            value = list(value.items())  # e.g. attributes given as a dict
        item = self.item
        if isinstance(item, _ClassSpec) and isinstance(value, (str, Node)):
            # as pandoc's Lua: a string where a list of inlines goes is its
            # words and spaces, and where a list of blocks goes, Plain text;
            # one inline where inlines go, or one block (or inline) where
            # blocks go, is a list of it
            texts = issubclass(_CLASSES["Str"], item.cls)
            if texts or issubclass(_CLASSES["Plain"], item.cls):
                if isinstance(value, str):
                    words = text_inlines(value)
                    return self.cls(self, words if texts else [_new("Plain", *words)])
                if isinstance(value, item.cls) or not texts and isinstance(value, _inline()):
                    return self.cls(self, [value])
        if isinstance(value, (str, bytes, Node, Mapping)) or not isinstance(value, Iterable):
            hint = ""
            if self.item.accepts_node_type(type(value)):
                hint = f" (a single {type(value).__name__}; wrap it in a list)"
            self.fail(label, key, value, hint)
        if isinstance(value, (set, frozenset)):
            self.fail(label, key, value, " (a set has no order)")
        return self.cls(self, value)

    def decode(self, j: Any) -> Any:
        if type(j) is not list:
            raise _Bad("a list", j)
        dec = self.item.decode
        it = iter(j)
        try:
            return _list(self, [dec(x) for x in it])
        except _Bad as e:
            # where the iterator stopped. (Decoding the elements again to
            # find it doubled the work at every level of nesting.)
            e.path.append(len(j) - length_hint(it) - 1)
            raise

    def encode(self, value: Any) -> Any:
        if not isinstance(value, list):
            raise _Bad("a list", value)
        enc = self.item.encode
        it = iter(value)
        try:
            return [enc(x) for x in it]
        except _Bad as e:
            e.path.append(len(value) - length_hint(it) - 1)
            raise


class _MaybeSpec(_Spec):
    def __init__(self, item: _Spec, label: str) -> None:
        self.item, self.label = item, label
        self.has_nodes = item.has_nodes

    def name(self) -> str:
        return f"{self.item.name()} or None"

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        return None if value is None else self.item.coerce(value, label, key)

    def decode(self, j: Any) -> Any:
        return None if j is None else self.item.decode(j)

    def encode(self, value: Any) -> Any:
        return None if value is None else self.item.encode(value)


class _MapSpec(_Spec):
    def __init__(self, value: _Spec, label: str) -> None:
        self.value, self.label = value, label
        self.has_nodes = value.has_nodes

    def name(self) -> str:
        return f"a dict of str to {self.value.name()}"

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        if type(value) is NodeDict and value._spec is self:
            return _dict(self, value)  # checked already; a copy: one map, one field
        if not isinstance(value, Mapping):
            self.fail(label, key, value)
        return NodeDict(self, value)

    def decode(self, j: Any) -> Any:
        if type(j) is not dict:
            raise _Bad("an object", j)
        dec = self.value.decode
        out = {}
        for k, x in j.items():
            try:
                out[k] = dec(x)
            except _Bad as e:
                e.path.append(k)
                raise
        return _dict(self, out)

    def encode(self, value: Any) -> Any:
        if not isinstance(value, dict):
            raise _Bad("a dict", value)
        enc = self.value.encode
        out = {}
        for k, x in value.items():
            try:
                if not isinstance(k, str):
                    raise _Bad("a str key", k)
                out[k] = enc(x)
            except _Bad as e:
                e.path.append(k)
                raise
        return out


class _TupleSpec(_Spec):
    def __init__(self, items: list[_Spec], label: str) -> None:
        self.items, self.label = items, label
        self.has_nodes = any(i.has_nodes for i in items)

    def name(self) -> str:
        return f"a {len(self.items)}-tuple ({', '.join(i.name() for i in self.items)})"

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Iterable):
            self.fail(label, key, value)
        value = tuple(value)
        if len(value) != len(self.items):
            self.fail(label, key, value)
        where = label if label is not None else self.label
        if key is not None:
            where += f"[{key}]"
        return tuple(s.coerce(v, where, i) for i, (s, v) in enumerate(zip(self.items, value)))

    def decode(self, j: Any) -> Any:
        if type(j) is not list or len(j) != len(self.items):
            raise _Bad(f"a list of {len(self.items)}", j)
        out = []
        for i, (s, x) in enumerate(zip(self.items, j)):
            try:
                out.append(s.decode(x))
            except _Bad as e:
                e.path.append(i)
                raise
        return tuple(out)

    def encode(self, value: Any) -> Any:
        if not isinstance(value, tuple) or len(value) != len(self.items):
            raise _Bad(self.name(), value)
        out = []
        for i, (s, x) in enumerate(zip(self.items, value)):
            try:
                out.append(s.encode(x))
            except _Bad as e:
                e.path.append(i)
                raise
        return out


class _EnumSpec(_Spec):
    def __init__(self, cls: type[Enum], label: str) -> None:
        self.cls, self.label = cls, label

    def name(self) -> str:
        return f"a {self.cls.__name__}"

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        if isinstance(value, self.cls):
            return value
        if type(value) is str and value in self.cls.__members__:
            return self.cls[value]
        names = ", ".join(self.cls.__members__)
        self.fail(label, key, value, f" (one of: {names})")

    def decode(self, j: Any) -> Any:
        try:
            return self.cls[j["t"]]
        except (KeyError, TypeError):
            raise _Bad(f"a {self.cls.__name__}", j) from None

    def encode(self, value: Any) -> Any:
        if not isinstance(value, self.cls):
            raise _Bad(self.name(), value)
        return {"t": value.name}


class _ClassSpec(_Spec):
    """A pandoc type that is a class: a sum's base class, or a product."""

    has_nodes = True

    def __init__(self, cls: type[Node], label: str) -> None:
        self.cls, self.label = cls, label

    def name(self) -> str:
        name = self.cls.__name__
        if _is_sum(self.cls):
            return name.removesuffix("Base")
        return f"{_article(name)} {name}"

    def accepts_node_type(self, ty: type) -> bool:
        return issubclass(ty, self.cls)

    def coerce(self, value: Any, label: str | None = None, key: Any = None) -> Any:
        cls = self.cls
        if isinstance(value, cls):
            return value
        convert = getattr(cls, "_convert", None)
        if convert is not None:
            converted = convert(value)
            if converted is not None:
                return converted
        if (
            cls._encoding == "array"
            and _is_product(cls)
            and isinstance(value, (tuple, list))
            and len(value) == len(cls._fields)
        ):
            where = label if label is not None else self.label
            return _make(
                cls, [cls._specs[f].coerce(v, f"{where}.{f}") for f, v in zip(cls._fields, value)]
            )
        if _is_sum(cls):
            # as pandoc's Lua: a string is a Str where one inline goes; where
            # one block goes, a string is Plain text, and an inline or a
            # list of inlines (or strings: a Str each) a Plain of them
            if isinstance(value, str):
                if issubclass(_CLASSES["Str"], cls):
                    return _new("Str", value)
                if issubclass(_CLASSES["Plain"], cls):
                    return _new("Plain", *text_inlines(value))
            elif issubclass(_CLASSES["Plain"], cls):
                inline = _inline()
                if isinstance(value, inline):
                    return _plain([value])
                if isinstance(value, (list, tuple)) and all(
                    isinstance(v, (inline, str)) for v in value
                ):
                    return _plain(value)
        hint = ""
        if isinstance(value, (list, tuple)) and value and all(isinstance(v, cls) for v in value):
            hint = " (a list; this takes one)"
        self.fail(label, key, value, hint)

    def decode(self, j: Any) -> Any:
        return _SPEC_OF[self.cls].decode(j)

    def encode(self, value: Any) -> Any:
        if not isinstance(value, self.cls):
            raise _Bad(self.name(), value)
        return _SPEC_OF[self.cls].encode(value)


# -- codecs of each pandoc type -----------------------------------------------


class _SumCodec:
    """{"t": Con} / {"t": Con, "c": x} / {"t": Con, "c": [x, ...]}."""

    def __init__(self, base: type[Node], cons: list[type[Node]]) -> None:
        self.base = base
        self.cons = {c._tag: c for c in cons}

    def decode(self, j: Any) -> Any:
        try:
            cls = self.cons[j["t"]]
        except (KeyError, TypeError):
            raise _Bad(_ClassSpec(self.base, "").name(), j) from None
        enc = cls._encoding
        specs = cls._spec_list
        if enc == "none":
            return _make(cls, [])
        if "c" not in j:
            raise _Bad(f"{cls.__name__} with contents", j, f"{cls.__name__} without")
        c = j["c"]
        if enc == "value":
            try:
                return _make(cls, [specs[0].decode(c)])
            except _Bad as e:
                e.path.append(cls._fields[0])
                raise
        if type(c) is not list or len(c) != len(specs):
            got = (
                f"{cls.__name__} with {len(c)}"
                if type(c) is list
                else f"{cls.__name__} with {_describe_json(c)}"
            )
            raise _Bad(f"{cls.__name__} with {len(specs)} fields", j, got)
        return _make(cls, _decode_fields(cls, specs, c))

    def encode(self, value: Any) -> Any:
        cls = type(value)
        enc = cls._encoding
        if enc == "none":
            return {"t": cls._tag}
        values = _encode_fields(value)
        if enc == "value":
            return {"t": cls._tag, "c": values[0]}
        if enc is None:  # the type's own class, not one of its constructors'
            raise _Bad(f"one of {_ClassSpec(self.base, '').name()}'s constructors", value)
        return {"t": cls._tag, "c": values}


def _decode_fields(cls: type[Node], specs: list[_Spec], values: Iterable) -> list:
    out = []
    for f, s, x in zip(cls._fields, specs, values):
        try:
            out.append(s.decode(x))
        except _Bad as e:
            e.path.append(f)
            raise
    return out


def _encode_fields(value: Node) -> list:
    out = []
    for f, s in zip(value._fields, value._spec_list):
        try:
            out.append(s.encode(getattr(value, f)))
        except _Bad as e:
            e.path.append(f)
            raise
    return out


class _ProductCodec:
    def __init__(self, cls: type[Node]) -> None:
        self.cls = cls

    def decode(self, j: Any) -> Any:
        cls = self.cls
        specs = cls._spec_list
        enc = cls._encoding
        if enc == "array":
            if type(j) is not list or len(j) != len(specs):
                got = f"{len(j)}: {_describe_json(j)}" if type(j) is list else None
                raise _Bad(f"a list of {len(specs)} ({cls.__name__})", j, got)
            return _make(cls, _decode_fields(cls, specs, j))
        if enc == "value":
            try:
                return _make(cls, [specs[0].decode(j)])
            except _Bad as e:
                e.path.append(cls._fields[0])
                raise
        if type(j) is not dict:
            raise _Bad(f"an object ({cls.__name__})", j)
        version = None
        if enc == "root":
            version = j.get("pandoc-api-version")
            if type(version) is not list or not readable(version):
                err = _Bad(f"pandoc-api-version {_versions()}", version)
                err.path.append("pandoc-api-version")
                raise err
        values = []
        for f in cls._fields:
            key = cls._keys[f]
            if key not in j:
                raise _Bad(f"{cls.__name__} with {key!r}", j, "one without")
            values.append(j[key])
        node = _make(cls, _decode_fields(cls, specs, values))
        if version is not None:
            set_version(node, version)
        return node

    def encode(self, value: Any) -> Any:
        cls = self.cls
        values = _encode_fields(value)
        enc = cls._encoding
        if enc == "array":
            return values
        if enc == "value":
            return values[0]
        out = {cls._keys[f]: v for f, v in zip(cls._fields, values)}
        if enc == "root":
            out = {"pandoc-api-version": list(value.api_version), **out}
        return out


# -- reading the declarations ---------------------------------------------------

_SPEC_OF: dict[type, Any] = {}  # pandoc type (sum base / product) -> codec
_CLASSES: dict[str, type] = {}
_TAG_OWNER: dict[str, str] = {}


def _is_sum(cls: type) -> bool:
    return cls.__dict__.get("_kind") == "sum"


def _is_product(cls: type) -> bool:
    return cls.__dict__.get("_kind") == "product"


def _sum_of(cls: type) -> type | None:
    """The sum type a constructor class belongs to (None for others)."""
    for base in cls.__mro__:
        if _is_sum(base):
            return base
    return None


def _spec(hint: Any, label: str) -> _Spec:
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if hint in (str, int, float, bool):
        return _PrimSpec(hint, label)
    if origin is list:
        return _ListSpec(_spec(args[0], label + "[*]"), label)
    if origin is dict:
        return _MapSpec(_spec(args[1], label + "[*]"), label)
    if origin is tuple:
        return _TupleSpec([_spec(a, f"{label}[{i}]") for i, a in enumerate(args)], label)
    if origin in (typing.Union, types.UnionType) and len(args) == 2 and type(None) in args:
        inner = args[0] if args[1] is type(None) else args[1]
        return _MaybeSpec(_spec(inner, label), label)
    if isinstance(hint, type) and issubclass(hint, Enum):
        return _EnumSpec(hint, label)
    if isinstance(hint, type) and issubclass(hint, Node):
        return _ClassSpec(hint, label)
    raise TypeError(f"{label}: can't check values of type {hint!r}")


def finalize(namespace: dict[str, Any], reads: tuple[tuple[int, ...], ...]) -> None:
    """Read the declarations in a generated module's namespace; ``reads`` are
    the versions of pandoc-types a document may have."""
    global _READS
    _READS = reads
    classes = [
        v
        for v in namespace.values()
        if isinstance(v, type)
        and issubclass(v, Node)
        and v is not Node
        and v.__module__ == namespace["__name__"]
    ]
    for cls in classes:
        _CLASSES[cls.__name__] = cls
    for cls in classes:
        if _is_sum(cls):
            continue
        hints = inspect.get_annotations(cls, globals=namespace, eval_str=True)
        cls._fields = tuple(f for f in cls.__slots__ if f != "_api_version")
        cls._specs = {f: _spec(hints[f], f"{cls.__name__}.{f}") for f in cls._fields}
        cls._spec_list = [cls._specs[f] for f in cls._fields]
        cls._setters = tuple(cls.__dict__[f].__set__ for f in cls._fields)
        cls._tag = cls.__name__
    for cls in classes:
        if _is_sum(cls):
            cons = [c for c in classes if cls in c.__bases__]
            _SPEC_OF[cls] = _SumCodec(cls, cons)
            for c in cons:
                _TAG_OWNER[c._tag] = cls.__name__.removesuffix("Base")
        elif _is_product(cls):
            _SPEC_OF[cls] = _ProductCodec(cls)


# -- constructors ---------------------------------------------------------------


def _inline() -> type:
    """The class of inlines (the type of Str)."""
    return _CLASSES["Str"].__mro__[1]


def _plain(content: Iterable) -> Node:
    """A Plain of these inlines (strings: a Str each, not split)."""
    node = _new("Plain")
    node.content = list(content)  # type: ignore[attr-defined]
    return node


def _new(name: str, *args: Any) -> Node:
    """A node of a generated class, by name (``_core`` can't import them)."""
    cls: Any = _CLASSES[name]
    return cls(*args)


def text_inlines(s: str) -> list[Node]:
    """Words and spaces, as pandoc-types' ``text`` (and pandoc's Lua) split
    a string: ``Str`` for each run of non-spaces, and for each run of
    spaces ``SoftBreak`` if it has a newline, else ``Space``."""
    out: list[Node] = []
    for m in _WORDS.finditer(s):
        run = m.group()
        if run[0] in _SPACES:
            out.append(_new("SoftBreak" if "\n" in run or "\r" in run else "Space"))
        else:
            out.append(_new("Str", run))
    return out


_SPACES = " \t\n\r"
_WORDS = re.compile(r"[ \t\n\r]+|[^ \t\n\r]+")


_MISSING = object()


def _plan(cls: type[Node]) -> tuple:
    """How a class's constructor sets each field (in field order), and its
    required fields; made once (``cls._plan``)."""
    plan = cls.__dict__.get("_plan")
    if plan is None:
        steps = []
        for f, setter in zip(cls._fields, cls._setters):
            spec = cls._specs[f]
            # True: the items may be one string (Para("a b")); None: none
            # may be a list (MetaList(*items), whose items convert from
            # plain values, a list to a MetaList)
            textual: bool | None = False
            if (
                f == cls._variadic
                and isinstance(spec, _ListSpec)
                and isinstance(spec.item, _ClassSpec)
            ):
                if _takes_text(spec.item.cls):
                    textual = True
                elif getattr(spec.item.cls, "_convert", None) is not None:
                    textual = None
            steps.append((setter, spec.coerce, textual, cls._defaults.get(f, _MISSING), spec))
        required = tuple(f for f in cls._fields if f not in cls._defaults)
        plan = (tuple(steps), required)
        type.__setattr__(cls, "_plan", plan)
    return plan


def init(self: Node, values: tuple) -> None:
    """Set a node's fields (in field order), from a generated ``__init__``:
    each checked as setting it is.

    ``None`` stands for the field's default where it has one.
    """
    cls = type(self)
    plan = cls._plan or _plan(cls)
    steps = plan[0]
    if len(steps) == 1:  # (the most made: Str, Emph, ...)
        set_, coerce, textual, default, spec = steps[0]
        v = values[0]
        if textual is True and len(v) == 1 and isinstance(v[0], str):
            v = v[0]
        elif textual is None:
            _no_lists(cls, spec, v)
        if v is None and default is not _MISSING:
            v = spec.decode(default)
        set_(self, coerce(v))
        return
    for (set_, coerce, textual, default, spec), v in zip(steps, values):
        if textual is True and len(v) == 1 and isinstance(v[0], str):
            v = v[0]  # Para("a b"): the whole list as one string, as in Lua
        elif textual is None:
            _no_lists(cls, spec, v)
        if v is None and default is not _MISSING:
            v = spec.decode(default)
        set_(self, coerce(v))


def _no_lists(cls: type[Node], spec: _ListSpec, items: tuple) -> None:
    """A list among the items a constructor takes as arguments, where a
    plain list would convert to one item (``MetaList([a, b])``, Lua's
    ``pandoc.MetaList{a, b}``): refused, as a list where one node goes is
    anywhere else, rather than silently one item holding a list."""
    for i, x in enumerate(items):
        if isinstance(x, (list, tuple)):
            spec.item.fail(
                f"{cls.__name__}.{cls._variadic}",
                i,
                x,
                f" (a list; {cls.__name__}(*items) takes the items as arguments)",
            )


def _takes_text(cls: type) -> bool:
    """Whether a list of ``cls`` can be given as one string: inlines, blocks."""
    return issubclass(_CLASSES["Str"], cls) or issubclass(_CLASSES["Plain"], cls)


def flat(cls: type[Node], owner: str, field: str, given: Any, parts: tuple) -> Any:
    """A product field given whole (``attr=``) or by its parts
    (``identifier=``, ...: in field order)."""
    required = _plan(cls)[1]
    if given is None:
        missing = [f for f, v in zip(cls._fields, parts) if v is None and f in required]
        if missing:
            raise TypeError(f"{owner}() needs {', '.join(m + '=' for m in missing)} (or {field}=)")
        node = object.__new__(cls)
        init(node, parts)
        return node
    changed = [
        f
        for f, v in zip(cls._fields, parts)
        if (v is not None if f in required else cls._specs[f].coerce(v) != Node._default_of(cls, f))
    ]
    if changed:
        raise TypeError(
            f"{owner}(): give either {field}= or {', '.join(c + '=' for c in changed)}, not both"
        )
    return given
