"""One Python object model, including across switches of the JSON codec."""

import asyncio
import copy
import json
import pickle
from importlib.util import find_spec
from types import SimpleNamespace

import panir as p
import pytest
from conftest import CORPUS, jsonl
from panir import _backend

native = pytest.mark.skipif(find_spec("_panir_rust") is None, reason="needs panir-rust")


@pytest.fixture
def extension(monkeypatch):
    """Control extension discovery without changing the interpreter's imports."""
    _backend._rust.cache_clear()
    _backend._rust_if_usable.cache_clear()
    monkeypatch.delenv("PANIR_BACKEND", raising=False)
    yield
    _backend._rust.cache_clear()
    _backend._rust_if_usable.cache_clear()


def test_optional(monkeypatch, extension):
    def missing(name):
        raise ModuleNotFoundError(name=name)

    monkeypatch.setattr(_backend, "import_module", missing)
    assert p.active_backend() == "python"
    with pytest.raises(ImportError, match=r"panir\[rust\]"), p.backend("rust"):
        pytest.fail("must fail on entry")
    assert p.active_backend() == "python"
    monkeypatch.setenv("PANIR_BACKEND", "rust")
    with pytest.raises(ImportError):
        p.dumps(p.Pandoc())
    with p.backend("python"):
        assert p.loads(p.dumps(p.Pandoc())) == p.Pandoc()
    monkeypatch.setenv("PANIR_BACKEND", "typo")
    with pytest.raises(ValueError, match="typo"):
        p.active_backend()
    with pytest.raises(ValueError, match="typo"), p.backend("typo"):
        pytest.fail("must fail on entry")


def test_broken_extension_is_not_missing(monkeypatch, extension):
    def broken(name):
        raise ModuleNotFoundError(name="some_dependency")

    monkeypatch.setattr(_backend, "import_module", broken)
    with pytest.raises(ModuleNotFoundError), p.backend("rust"):
        pytest.fail("must fail on entry")
    with pytest.warns(RuntimeWarning, match="Python codec"):
        assert p.active_backend() == "python"
    with p.backend("python"):
        assert p.active_backend() == "python"


@pytest.mark.parametrize("wrong", ["version", "schema_id"])
def test_mismatch(monkeypatch, extension, wrong):
    module = SimpleNamespace(version=p.__version__, schema_id=p._types._SCHEMA_ID)
    setattr(module, wrong, "incompatible")
    monkeypatch.setattr(_backend, "import_module", lambda _: module)
    with pytest.raises(ImportError, match="does not match"), p.backend("rust"):
        pytest.fail("must fail on entry")
    # chosen by nobody, it stops nothing: said once
    with pytest.warns(RuntimeWarning, match="does not match") as said:
        assert p.active_backend() == "python"
        assert p.loads(p.dumps(p.Pandoc())) == p.Pandoc()
    assert len(said) == 1


def test_filter_calls_codec_once_and_never_replays_a_callback(monkeypatch):
    calls = []

    class Codec:
        def loads(self, data):
            calls.append(("read", data))
            return p.Pandoc(p.Para("one"))

        def dumps(self, doc):
            calls.append(("write", p.stringify(doc)))
            return None  # ask the Python writer

    monkeypatch.setattr(_backend, "_rust", Codec)
    f = p.Filter()

    @f.on(p.Str)
    def change(s):
        calls.append(("filter", s.text))
        s.text = "two"

    with p.backend("rust"):
        out = f.run_json("input")
    assert calls == [("read", b"input"), ("filter", "one"), ("write", "two")]
    with p.backend("python"):
        assert p.loads(out) == p.Pandoc(p.Para("two"))


@native
def test_auto_and_context_isolation():
    async def task(which):
        with p.backend(which):
            await asyncio.sleep(0)
            assert p.active_backend() == which
            with p.backend("auto"):
                assert p.active_backend() == "rust"
            assert p.active_backend() == which

    async def both():
        await asyncio.gather(task("rust"), task("python"))

    asyncio.run(both())


@native
def test_corpus_without_fallback():
    # A silent fallback for every document would otherwise pass the same tests.
    with p.backend("rust"):
        codec = _backend.codec()
    for name in ("arbitrary", "pandoc"):
        for line in (CORPUS / f"{name}.jsonl").read_bytes().split(b"\n"):
            if line:
                doc = codec.loads(line)
                assert doc == p.Pandoc.from_json(json.loads(line))
                assert codec.dumps(doc).encode() == line


@native
def test_diagnostics():
    for case in jsonl("invalid.jsonl"):
        errors = []
        for which in ("python", "rust"):
            with p.backend(which), pytest.raises(p.ASTDecodeError) as exc:
                p.loads(json.dumps(case["document"]))
            errors.append((exc.value.path, str(exc.value)))
        assert errors[0] == errors[1]
        assert list(errors[0][0]) == case["path"]


@native
@pytest.mark.parametrize(("reader", "writer"), [("python", "rust"), ("rust", "python")])
def test_switch_with_live_references(reader, writer):
    f = p.Filter()
    seen = []

    @f.on(p.Str)
    def keep(s, ctx):
        seen.append((s, ctx))

    with p.backend(reader):
        doc = p.loads(p.dumps(p.Pandoc(p.Para("hi"), meta={"z": True, "a": False})))
    with p.backend(writer):
        assert type(doc) is p.Pandoc
        assert type(doc.blocks) is p.NodeList and type(doc.meta) is p.NodeDict
        word = doc.blocks[0].content[0]
        assert f(doc) is doc
        doc.blocks.clear()
        s, ctx = seen[0]
        assert word is s and type(s) is p.Str
        assert ctx.doc is doc and ctx.where == "blocks[0].content[0]"
        word.text = "hello"
        doc.blocks.append(p.Para(word))
        assert doc.blocks[0].content[0] is word
        with pytest.raises(p.ASTTypeError):
            doc.blocks.append(42)
        assert pickle.loads(pickle.dumps(doc)) == copy.deepcopy(doc) == doc
        text = p.dumps(doc)
    with p.backend(reader):
        assert p.loads(text) == doc
        assert list(p.loads(text).meta) == ["z", "a"]
