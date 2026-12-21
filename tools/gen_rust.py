#!/usr/bin/env python3
"""Generate rust/src/generated.rs from schema/pandoc-ast.json.

Rust has no run-time reflection, so unlike Python's the generated code here
is more than declarations: it is what a derive would write. Types:

- a sum type is an enum, adjacently tagged (``#[serde(tag = "t", content =
  "c")]``), which is pandoc-types' encoding: a constructor without fields is a
  unit variant (``Inline::Space``), one with one field holds it
  (``Inline::Str(Text)``), one with more holds a struct of the same name
  with named fields, boxed (``Block::Header(Box<Header>)``), encoded as an
  array. Boxed, so that every variant is small: an ``Inline`` or ``Block``
  is 32 bytes, not the size of its biggest struct (152 and 360). A box
  encodes as what it holds, and ``From<Header> for Block`` builds one;
- a product is a struct: encoded as an array (``Attr``), as an object with
  pandoc-types' keys (``Citation``), or as the document (``Pandoc``);
- an enum-like type is an internally tagged enum: ``{"t": "InlineMath"}``;
- an alias is a type alias;
- pandoc-types' ``Text`` is ``Text`` (``text.rs``): a string that keeps up
  to 22 bytes in place, in the 24 bytes a ``String`` takes.

And ``VisitMut``: a method per type, whose default visits the children, to
override for a filter (as syn's ``visit_mut``); and ``Visit``, the same
reading only (``&``, no copy to walk a part of a document; ``walk_*_ref``).

    python3 tools/gen_rust.py
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "rust/src/generated.rs"

PRIM = {"string": "Text", "int": "i64", "double": "f64", "bool": "bool"}
# lists read through a stack (lib.rs, ``List``), to their length
STACKED = {"Vec<Inline>": "crate::List<Inline>", "Vec<Block>": "crate::List<Block>"}
KEYWORDS = {
    "type",
    "match",
    "ref",
    "mod",
    "move",
    "fn",
    "impl",
    "use",
    "where",
    "self",
    "loop",
    "box",
    "yield",
    "async",
    "await",
    "dyn",
    "abstract",
    "final",
    "override",
}


def snake(name: str) -> str:
    out = ""
    for i, ch in enumerate(name):
        if ch.isupper() and i and not name[i - 1].isupper():
            out += "_"
        out += ch.lower()
    return out


def tagged(name: str) -> str:
    """A constructor without contents, as pandoc's JSON."""
    return json.dumps({"t": name}, separators=(",", ":"))


def rust_str(text: str) -> str:
    """A Rust string literal."""
    return json.dumps(text)


def ident(name: str) -> str:
    return f"r#{name}" if name in KEYWORDS else name


class Gen:
    def __init__(self, schema: dict) -> None:
        self.schema = schema
        self.types = {t["name"]: t for t in schema["types"]}
        self.out: list[str] = []

    def resolve(self, ty: dict) -> dict:
        while "ref" in ty and self.types[ty["ref"]]["kind"] == "alias":
            ty = self.types[ty["ref"]]["type"]
        return ty

    def rust(self, ty: dict) -> str:
        if "prim" in ty:
            return PRIM[ty["prim"]]
        if "ref" in ty:
            return ty["ref"]
        if "list" in ty:
            return f"Vec<{self.rust(ty['list'])}>"
        if "maybe" in ty:
            return f"Option<{self.rust(ty['maybe'])}>"
        if "map" in ty:
            return f"MetaFields<{self.rust(ty['map'][1])}>"
        if "tuple" in ty:
            return f"({', '.join(self.rust(t) for t in ty['tuple'])})"
        raise ValueError(ty)

    def default_expr(self, ty: dict, value) -> str:
        r = self.resolve(ty)
        if value is None:
            return "None"
        if "list" in r:
            return "Vec::new()"
        if "map" in r:
            return "MetaFields::new()"
        if "ref" in r:
            t = self.types[r["ref"]]
            if t["kind"] == "enum":
                return f"{t['name']}::{value['t']}"
            if t["kind"] == "sum":
                return f"{t['name']}::{value['t']}"
            return f"{t['name']}::default()"
        if r.get("prim") == "string":
            return "Text::new()" if value == "" else f"Text::from({json.dumps(value)})"
        return json.dumps(value)

    def has_default(self, t: dict) -> bool:
        return all("default" in f for f in t["fields"])

    # -- declarations -------------------------------------------------------

    def generate(self) -> str:
        api = self.schema["pandoc-api-version"]
        o = self.out
        o.append(HEADER.format(api=".".join(map(str, api))))
        o.append(
            f"/// The pandoc-types API version these types are for.\n"
            f"pub const PANDOC_API_VERSION: [i64; {len(api)}] = {api!r};\n\n"
            f"/// The versions whose JSON is the same, which are read.\n"
            f"pub(crate) const READS: &[[i64; 2]] = &{self.schema['reads']!r};\n\n"
        )
        for t in self.schema["types"]:
            getattr(self, t["kind"])(t)
        self.visitor(True)
        self.visitor(False)
        self.locator()
        return "".join(o)

    def alias(self, t: dict) -> None:
        name, target = t["name"], self.rust(t["type"])
        self.out.append(f"/// pandoc's `{name}`.\npub type {name} = {target};\n\n")

    def enum(self, t: dict) -> None:
        o = self.out
        o.append(f"/// pandoc's `{t['name']}`.\n")
        o.append("#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize)]\n")
        o.append('#[serde(tag = "t")]\n')
        o.append(f"pub enum {t['name']} {{\n")
        o.extend(f"    {v},\n" for v in t["values"])
        o.append("}\n\n")
        name = t["name"]
        tags = ", ".join(json.dumps(v) for v in t["values"])
        arms = "".join(f'                "{v}" => {name}::{v},\n' for v in t["values"])
        o.append(ENUM_DE.format(name=name, tags=tags, arms=arms))
        self.json_impl(
            name,
            "out.push_str(match self {\n"
            + "".join(f"    {name}::{v} => {rust_str(tagged(v))},\n" for v in t["values"])
            + "});",
        )

    def sum(self, t: dict) -> None:
        o = self.out
        structs = []
        # a Double has no Eq or Hash: a type with one compares it by its bits
        double = any(
            len(c["fields"]) == 1 and self.rust(c["fields"][0]["type"]) == "f64"
            for c in t["constructors"]
        )
        derives = "Debug, Clone, " + ("" if double else "PartialEq, Eq, Hash, ") + "Serialize"
        o.append(f"/// pandoc's `{t['name']}`.\n")
        o.append(f"#[derive({derives})]\n")
        o.append('#[serde(tag = "t", content = "c")]\n')
        o.append(f"pub enum {t['name']} {{\n")
        for c in t["constructors"]:
            n = len(c["fields"])
            if n == 0:
                o.append(f"    {c['name']},\n")
            elif n == 1:
                ty = self.rust(c["fields"][0]["type"])
                # pandoc's JSON writes a Double as Haskell shows it
                attr = '#[serde(serialize_with = "crate::aeson_double")] ' if ty == "f64" else ""
                o.append(f"    {c['name']}({attr}{ty}),\n")
            else:
                o.append(f"    {c['name']}(Box<{c['name']}>),\n")
                structs.append(c)
        o.append("}\n\n")
        if double:
            self.bitwise_eq(t)
        self.sum_de(t)
        arms = []
        for c in t["constructors"]:
            cn, n = c["name"], len(c["fields"])
            if n == 0:
                arms.append(f"    {t['name']}::{cn} => out.push_str({rust_str(tagged(cn))}),\n")
                continue
            double = n == 1 and self.rust(c["fields"][0]["type"]) == "f64"
            write = "crate::write_double(*x, out)" if double else "x.json(out)"
            head = rust_str(tagged(cn)[:-1] + ',"c":')
            arms.append(
                f"    {t['name']}::{cn}(x) => {{ out.push_str({head});"
                f" {write}; out.push('}}'); }}\n"
            )
        self.json_impl(t["name"], "match self {\n" + "".join(arms) + "}")
        name = t["name"]
        tags = "".join(
            f'            {name}::{c["name"]} {{ .. }} => "{c["name"]}",\n'
            for c in t["constructors"]
        )
        o.append(
            f"impl {name} {{\n"
            f"    /// The constructor's name, as in pandoc's JSON (`\"t\"`) and Lua\n"
            f"    /// (`el.tag`, `el.t`).\n"
            f"    pub fn tag(&self) -> &'static str {{\n"
            f"        match self {{\n{tags}        }}\n    }}\n}}\n\n"
        )
        for c in structs:
            o.append(
                f"impl From<{c['name']}> for {t['name']} {{\n"
                f"    fn from(x: {c['name']}) -> Self {{\n"
                f"        {t['name']}::{c['name']}(Box::new(x))\n    }}\n}}\n\n"
            )
        for c in structs:
            if c["name"] in self.types:
                raise SystemExit(f"constructor {c['name']} clashes with a type name")
            self.struct(c, "array", f"pandoc's `{c['name']}`, a `{t['name']}`.")

    def bitwise_eq(self, t: dict) -> None:
        """``PartialEq``, ``Eq`` and ``Hash`` for a sum type with a Double: the
        same when the same bits (a NaN, pandoc's ``null``, equals itself)."""
        name, eqs, hashes = t["name"], [], []
        for c in t["constructors"]:
            cn, fs = c["name"], c["fields"]
            if not fs:
                eqs.append(f"({name}::{cn}, {name}::{cn}) => true,\n")
            elif len(fs) == 1 and self.rust(fs[0]["type"]) == "f64":
                eqs.append(f"({name}::{cn}(a), {name}::{cn}(b)) => a.to_bits() == b.to_bits(),\n")
                hashes.append(f"if let {name}::{cn}(x) = self {{ Hash::hash(&x.to_bits(), h); }}\n")
            else:
                raise SystemExit(f"gen_rust.py: {cn} beside a Double: add support for it")
        self.out.append(
            f"/// Equal when the same number, bit for bit: one that isn't a number\n"
            f"/// (pandoc's `null`) equals itself, so that `Eq` and `Hash` hold.\n"
            f"impl PartialEq for {name} {{\n"
            f"    fn eq(&self, other: &Self) -> bool {{\n"
            f"        match (self, other) {{\n{''.join(eqs)}_ => false,\n}}\n    }}\n}}\n\n"
            f"impl Eq for {name} {{}}\n\n"
            f"impl Hash for {name} {{\n"
            f"    fn hash<H: std::hash::Hasher>(&self, h: &mut H) {{\n"
            f"        Hash::hash(&std::mem::discriminant(self), h);\n"
            f"{''.join(hashes)}    }}\n}}\n\n"
        )

    def nests(self, name: str) -> bool:
        """Whether a value of the type can hold another of the same type."""
        seen: set[str] = set()

        def reach(ty: dict) -> bool:
            if "prim" in ty:
                return False
            if "ref" in ty:
                if ty["ref"] == name:
                    return True
                if ty["ref"] in seen:
                    return False
                seen.add(ty["ref"])
                t = self.types[ty["ref"]]
                if t["kind"] == "alias":
                    return reach(t["type"])
                cons = t.get("constructors", [t] if t["kind"] == "product" else [])
                return any(reach(f["type"]) for c in cons for f in c["fields"])
            return any(reach(x) for k in ("list", "maybe") if k in ty for x in [ty[k]]) or any(
                reach(x) for x in ty.get("tuple", ty.get("map", []))
            )

        t = self.types[name]
        return any(reach(f["type"]) for c in t["constructors"] for f in c["fields"])

    def no_double(self, ty: dict, where: str) -> None:
        """A Double is read and written by its own rules (not finite: null,
        "+inf", "-inf"), which only a constructor's single field gets."""
        ty = self.resolve(ty)
        if ty.get("prim") == "double":
            raise SystemExit(f"gen_rust.py: a Double in {where}: add support for it")
        for k in ("list", "maybe"):
            if k in ty:
                self.no_double(ty[k], where)
        for x in ty.get("tuple", ty.get("map", [])):
            self.no_double(x, where)

    def sum_de(self, t: dict) -> None:
        """Deserialize reading "t" then "c" in place, so that errors inside
        "c" keep their path (serde's derive buffers "c" and loses it)."""
        name = t["name"]
        tags = ", ".join(json.dumps(c["name"]) for c in t["constructors"])
        units = [c["name"] for c in t["constructors"] if not c["fields"]]
        stream, early = [], []
        for c in t["constructors"]:
            cn = c["name"]
            if not c["fields"]:
                skip = "map.next_value::<de::IgnoredAny>()?;"
                stream.append(f'{" " * 24}"{cn}" => {{ {skip} {name}::{cn} }}\n')
                early.append(f'                "{cn}" => {name}::{cn},\n')
            elif len(c["fields"]) == 1 and self.rust(c["fields"][0]["type"]) == "f64":
                # as pandoc's JSON has a Double: not only a number
                read = "map.next_value::<crate::Double>()?.0"
                stream.append(f'{" " * 24}"{cn}" => {name}::{cn}({read}),\n')
                later = "crate::contents::<crate::Double, E>(c)?.0"
                early.append(f'                "{cn}" => {name}::{cn}({later}),\n')
            else:
                if len(c["fields"]) == 1:
                    self.no_double(c["fields"][0]["type"], cn)
                ty = self.rust(c["fields"][0]["type"]) if len(c["fields"]) == 1 else ""
                if ty in STACKED:
                    read = f"map.next_value::<{STACKED[ty]}>()?.0"
                    later = f"crate::contents::<{STACKED[ty]}, E>(c)?.0"
                else:
                    read, later = "map.next_value()?", "crate::contents(c)?"
                stream.append(f'{" " * 24}"{cn}" => {name}::{cn}({read}),\n')
                early.append(f'                "{cn}" => {name}::{cn}({later}),\n')
        unit_arms = "".join(f'                    "{u}" => Some({name}::{u}),\n' for u in units)
        # a type that holds itself is read level by level: count them
        guard = "let _level = crate::Level::enter()?;\n                " if self.nests(name) else ""
        self.out.append(
            SUM_DE.format(
                name=name,
                tags=tags,
                stream="".join(stream),
                early="".join(early),
                units=unit_arms,
                guard=guard,
            )
        )

    def json_impl(self, name: str, body: str) -> None:
        """The type's JSON written straight into a string (lib.rs, ``Json``):
        what serde writes for it, at half the cost."""
        self.out.append(
            f"impl crate::Json for {name} {{\n"
            f"    fn json(&self, out: &mut String) {{\n{body}\n    }}\n}}\n\n"
        )

    def product(self, t: dict) -> None:
        self.struct(t, t["encoding"], f"pandoc's `{t['name']}`.")

    def struct(self, t: dict, encoding: str, doc: str) -> None:
        o = self.out
        name = t["name"]
        fields = t["fields"]
        derive_serde = encoding in ("object", "root")
        derives = ["Debug", "Clone", "PartialEq", "Eq", "Hash"]
        if encoding == "root":  # (these ignore the version: below)
            derives = ["Debug", "Clone"]
        if derive_serde:
            derives += ["Serialize", "Deserialize"]
        for f in fields:
            self.no_double(f["type"], name)
        o.append(f"/// {doc}\n#[derive({', '.join(derives)})]\n")
        if derive_serde:
            o.append('#[serde(remote = "Self")]\n')  # the traits: crate::object
        o.append(f"pub struct {name} {{\n")
        if encoding == "root":
            # not public: always a version pandoc reads (`api_version()`)
            o.append(
                '    #[serde(rename = "pandoc-api-version",'
                ' deserialize_with = "crate::api_version")]\n'
                "    pub(crate) api_version: Vec<i64>,\n"
            )
        for f in fields:
            serde = []
            if "key" in f and f["key"] != f["name"]:
                serde.append(f'rename = "{f["key"]}"')
            if derive_serde and self.rust(f["type"]) in STACKED:
                serde.append('deserialize_with = "crate::list"')
            if serde:
                o.append(f"    #[serde({', '.join(serde)})]\n")
            o.append(f"    pub {ident(f['name'])}: {self.rust(f['type'])},\n")
        o.append("}\n\n")
        if derive_serde:
            o.append(f"crate::object!({name});\n\n")
        if encoding == "root":
            eq = " && ".join(f"self.{ident(f['name'])} == other.{ident(f['name'])}" for f in fields)
            hashes = "".join(f"        self.{ident(f['name'])}.hash(h);\n" for f in fields)
            o.append(
                "/// The same document, whatever its version ([`Pandoc::api_version`]).\n"
                f"impl PartialEq for {name} {{\n    fn eq(&self, other: &Self) -> bool {{\n"
                f"        {eq}\n    }}\n}}\n\n"
                f"impl Eq for {name} {{}}\n\n"
                f"impl Hash for {name} {{\n    fn hash<H: std::hash::Hasher>(&self, h: &mut H) {{\n"
                f"{hashes}    }}\n}}\n\n"
            )
        if self.has_default(t):
            o.append(
                f"impl Default for {name} {{\n    fn default() -> Self {{\n        {name} {{\n"
            )
            if encoding == "root":
                o.append("            api_version: PANDOC_API_VERSION.to_vec(),\n")
            for f in fields:
                value = self.default_expr(f["type"], f["default"])
                o.append(f"            {ident(f['name'])}: {value},\n")
            o.append("        }\n    }\n}\n\n")
        if encoding in ("object", "root"):
            parts = [("pandoc-api-version", "api_version")] if encoding == "root" else []
            parts += [(f.get("key", f["name"]), ident(f["name"])) for f in fields]
            body = "".join(
                f"out.push_str({rust_str(('{' if i == 0 else ',') + json.dumps(key) + ':')});"
                f" self.{name_}.json(out);\n"
                for i, (key, name_) in enumerate(parts)
            )
            self.json_impl(name, body + "out.push('}');")
        elif encoding == "array":
            body = "".join(
                f"out.push({'[' if i == 0 else ','!r}); self.{ident(f['name'])}.json(out);\n"
                for i, f in enumerate(fields)
            )
            self.json_impl(name, body + "out.push(']');")
        elif encoding == "value":
            self.json_impl(name, f"self.{ident(fields[0]['name'])}.json(out);")
        if encoding == "array":
            refs = ", ".join(f"&self.{ident(f['name'])}" for f in fields)
            types = ", ".join(
                STACKED.get(self.rust(f["type"]), self.rust(f["type"])) for f in fields
            )
            names = ", ".join(ident(f["name"]) for f in fields)
            inits = ", ".join(
                f"{ident(f['name'])}: {ident(f['name'])}.0"
                if self.rust(f["type"]) in STACKED
                else ident(f["name"])
                for f in fields
            )
            o.append(
                f"impl Serialize for {name} {{\n"
                f"    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {{\n"
                f"        ({refs}).serialize(s)\n    }}\n}}\n\n"
            )
            o.append(
                f"impl<'de> Deserialize<'de> for {name} {{\n"
                f"    fn deserialize<D: Deserializer<'de>>(d: D)"
                f" -> Result<Self, D::Error> {{\n"
                f"        let ({names}) = <({types})>::deserialize(d)?;\n"
                f"        Ok({name} {{ {inits} }})\n    }}\n}}\n\n"
            )

    # -- the visitor ----------------------------------------------------------

    def node_types(self) -> list[dict]:
        return [t for t in self.schema["types"] if t["kind"] in ("sum", "product")]

    def holds_nodes(self, ty: dict) -> bool:
        ty = self.resolve(ty)
        if "prim" in ty:
            return False
        if "ref" in ty:
            return self.types[ty["ref"]]["kind"] in ("sum", "product")
        if "list" in ty:
            return self.holds_nodes(ty["list"])
        if "maybe" in ty:
            return self.holds_nodes(ty["maybe"])
        if "map" in ty:
            return self.holds_nodes(ty["map"][1])
        if "tuple" in ty:
            return any(self.holds_nodes(t) for t in ty["tuple"])
        return False

    def list_types(self) -> list[str]:
        """Sum types that appear in lists: they get a visit_<type>s method."""
        seen: list[str] = []

        def scan(ty: dict) -> None:
            ty = self.resolve(ty)
            if "list" in ty:
                inner = self.resolve(ty["list"])
                if (
                    "ref" in inner
                    and self.types[inner["ref"]]["kind"] == "sum"
                    and inner["ref"] not in seen
                ):
                    seen.append(inner["ref"])
                scan(ty["list"])
            for k in ("maybe",):
                if k in ty:
                    scan(ty[k])
            if "map" in ty:
                scan(ty["map"][1])
            if "tuple" in ty:
                for x in ty["tuple"]:
                    scan(x)

        for t in self.node_types():
            for c in t["constructors"] if t["kind"] == "sum" else [t]:
                for f in c["fields"]:
                    scan(f["type"])
        return seen

    def visit_expr(self, ty: dict, x: str, depth: int = 0, mut: bool = True) -> str | None:
        """A statement visiting ``x`` (a ``&mut`` place, or ``&``) of type ``ty``."""
        if not self.holds_nodes(ty):
            return None
        ty = self.resolve(ty)
        v = f"x{depth}"
        r, m = ("&mut ", "_mut") if mut else ("&", "")
        if "ref" in ty:
            return f"v.visit_{snake(ty['ref'])}({x});"
        if "list" in ty:
            inner = self.resolve(ty["list"])
            if "ref" in inner and inner["ref"] in self.lists:
                return f"v.visit_{snake(inner['ref'])}s({x});"
            body = self.visit_expr(ty["list"], v, depth + 1, mut)
            return f"for {v} in ({x}).iter{m}() {{ {body} }}"
        if "maybe" in ty:
            body = self.visit_expr(ty["maybe"], v, depth + 1, mut)
            return f"if let Some({v}) = ({x}).as{'_mut' if mut else '_ref'}() {{ {body} }}"
        if "map" in ty:
            body = self.visit_expr(ty["map"][1], v, depth + 1, mut)
            return f"for {v} in ({x}).values{m}() {{ {body} }}"
        if "tuple" in ty:
            parts = [
                self.visit_expr(t, f"{r}({x}).{i}", depth + 1, mut)
                for i, t in enumerate(ty["tuple"])
            ]
            return " ".join(p for p in parts if p)
        return None

    def visitor(self, mut: bool) -> None:
        """``VisitMut`` and its ``walk_*`` (``mut``), or ``Visit`` and its
        ``walk_*_ref``."""
        o = self.out
        self.lists = self.list_types()
        trait, r, suffix = ("VisitMut", "&mut ", "") if mut else ("Visit", "&", "_ref")
        o.append(VISITOR_DOC if mut else VISIT_DOC)
        o.append(f"pub trait {trait} {{\n")
        for t in self.node_types():
            n = snake(t["name"])
            o.append(
                f"    fn visit_{n}(&mut self, x: {r}{t['name']}) {{\n"
                f"        walk_{n}{suffix}(self, x)\n    }}\n"
            )
        for name in self.lists:
            n = snake(name)
            xs = f"&mut Vec<{name}>" if mut else f"&[{name}]"
            doc = "e.g. to splice or remove some" if mut else "e.g. to look at neighbours"
            o.append(
                f"    /// The {name}s of one list, {doc}.\n"
                f"    fn visit_{n}s(&mut self, xs: {xs}) {{\n"
                f"        walk_{n}s{suffix}(self, xs)\n    }}\n"
            )
        o.append("}\n\n")
        for name in self.lists:
            n = snake(name)
            xs = f"&mut Vec<{name}>" if mut else f"&[{name}]"
            it = "iter_mut" if mut else "iter"
            o.append(
                f"/// Visits each {name} of a list.\n"
                f"pub fn walk_{n}s{suffix}<V: {trait} + ?Sized>(v: &mut V, xs: {xs}) {{\n"
                f"    for x in xs.{it}() {{\n        v.visit_{n}(x);\n    }}\n}}\n\n"
            )
        for t in self.node_types():
            n = snake(t["name"])
            o.append(
                f"/// Visits the children of a {t['name']}.\n"
                f"#[allow(unused_variables)]\n"
                f"pub fn walk_{n}{suffix}<V: {trait} + ?Sized>(v: &mut V, x: {r}{t['name']}) {{\n"
            )
            if t["kind"] == "product":
                for f in t["fields"]:
                    s = self.visit_expr(f["type"], f"{r}x.{ident(f['name'])}", mut=mut)
                    if s:
                        o.append(f"    {s}\n")
            else:
                arms = []
                for c in t["constructors"]:
                    fs = c["fields"]
                    if len(fs) == 1:
                        s = self.visit_expr(fs[0]["type"], "y", mut=mut)
                        if s:
                            arms.append(f"        {t['name']}::{c['name']}(y) => {{ {s} }}\n")
                    elif len(fs) > 1:
                        stmts = [
                            self.visit_expr(f["type"], f"{r}y.{ident(f['name'])}", mut=mut)
                            for f in fs
                        ]
                        stmts = [s for s in stmts if s]
                        if stmts:
                            body = " ".join(stmts)
                            arms.append(f"        {t['name']}::{c['name']}(y) => {{ {body} }}\n")
                if arms:
                    o.append("    match x {\n")
                    o.extend(arms)
                    o.append("        _ => {}\n    }\n")
            o.append("}\n\n")

    def locate_expr(self, ty: dict, x: str, depth: int = 0) -> str | None:
        """Whether the target is in ``x`` (a ``&`` value of type ``ty``), the
        steps to it taken (``Path``, in path.rs)."""
        if not self.reaches_nodes(ty):
            return None
        ty = self.resolve(ty)
        v = f"x{depth}"
        if "ref" in ty:
            return f"({x}).locate(p)"
        if "list" in ty:
            return f"p.list({x}, |p, {v}| {self.locate_expr(ty['list'], v, depth + 1)})"
        if "maybe" in ty:
            return (
                f"({x}).as_ref().is_some_and(|{v}| {self.locate_expr(ty['maybe'], v, depth + 1)})"
            )
        if "map" in ty:
            return f"p.map({x}, |p, {v}| {self.locate_expr(ty['map'][1], v, depth + 1)})"
        if "tuple" in ty:
            parts = [
                (i, self.locate_expr(t, f"&({x}).{i}", depth + 1))
                for i, t in enumerate(ty["tuple"])
            ]
            return " || ".join(f"p.index({i}, |p| {e})" for i, e in parts if e)
        return None

    def reaches_nodes(self, ty: dict) -> bool:
        """Whether a value of the type can hold a node of a sum in lists (an
        inline, say), what a filter's error can be on: not an Attr."""
        ty = self.resolve(ty)
        if "ref" in ty:
            return ty["ref"] in self.located
        inner = [ty[k] for k in ("list", "maybe") if k in ty]
        inner += [ty["map"][1]] if "map" in ty else []
        return any(self.reaches_nodes(x) for x in inner + ty.get("tuple", []))

    def located_types(self) -> set[str]:
        """The sums in lists, and the types that can hold one."""
        located = set(self.lists)
        while True:
            more = {
                t["name"]
                for t in self.node_types()
                for c in t.get("constructors", [t])
                for f in c["fields"]
                if self.mentions(f["type"], located)
            }
            if more <= located:
                return located
            located |= more

    def mentions(self, ty: dict, names: set[str]) -> bool:
        ty = self.resolve(ty)
        if "ref" in ty:
            return ty["ref"] in names
        inner = [ty[k] for k in ("list", "maybe") if k in ty]
        inner += [ty["map"][1]] if "map" in ty else []
        return any(self.mentions(x, names) for x in inner + ty.get("tuple", []))

    def locate_fields(self, fields: list[dict], place: str) -> str:
        """The fields' ``locate_expr``s, each a step (its name); ``place``
        is the value holding them (``y`` for a constructor's only field)."""
        parts = []
        for f in fields:
            x = place if len(fields) == 1 and place == "y" else f"&{place}.{ident(f['name'])}"
            e = self.locate_expr(f["type"], x)
            if e:
                parts.append(f'p.field("{f["name"]}", |p| {e})')
        return " || ".join(parts)

    def locator(self) -> None:
        """``Locate`` (path.rs) for each type holding nodes: where a filter's
        error is, found once the walk has stopped."""
        o = self.out
        self.located = self.located_types()
        for t in self.node_types():
            name = t["name"]
            if name not in self.located:
                continue
            if t["kind"] == "product":
                body = self.locate_fields(t["fields"], "self")
            else:
                arms = []
                for c in t["constructors"]:
                    e = self.locate_fields(c["fields"], "y")
                    if e:
                        arms.append(f"            {name}::{c['name']}(y) => {e},\n")
                body = (
                    f"match self {{\n{''.join(arms)}            _ => false,\n        }}"
                    if arms
                    else ""
                )
            if not body:
                continue
            o.append(
                f"impl crate::path::Locate for {name} {{\n"
                f"    fn locate(&self, p: &mut crate::path::Path) -> bool {{\n"
                f"        {body}\n    }}\n}}\n\n"
            )


HEADER = """\
// GENERATED by tools/gen_rust.py from schema/pandoc-ast.json
// (pandoc-api-version {api}). Do not edit; regenerate instead.

//! pandoc's AST types, their JSON encoding, `VisitMut` and `Visit`.

#![allow(clippy::all)]

use serde::de;
use serde::{{Deserialize, Deserializer, Serialize, Serializer}};
use std::hash::Hash;

use crate::{{MetaFields, Text}};

"""

ENUM_DE = """\
impl<'de> Deserialize<'de> for {name} {{
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {{
        const TAGS: &[&str] = &[{tags}];
        let t = crate::de_tag(d, "{name}", TAGS)?;
        Ok(match t {{
{arms}            _ => unreachable!(),
        }})
    }}
}}

"""

SUM_DE = """\
impl<'de> Deserialize<'de> for {name} {{
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {{
        const TAGS: &[&str] = &[{tags}];
        struct V;
        impl<'de> de::Visitor<'de> for V {{
            type Value = {name};
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {{
                f.write_str("a {name}: {{\\"t\\": ..., \\"c\\": ...}}")
            }}
            fn visit_map<A: de::MapAccess<'de>>(self, mut map: A) -> Result<{name}, A::Error> {{
                {guard}let mut tag: Option<&'static str> = None;
                let mut value: Option<{name}> = None;
                let mut early: Option<Box<serde_json::value::RawValue>> = None;
                // keys and tags are matched, not copied
                while let Some(key) = map.next_key::<crate::Key>()? {{
                    if key == crate::Key::T {{
                        let t = crate::Tag::check(map.next_value_seed(crate::Tag(TAGS))?, TAGS)?;
                        value = match early.take() {{
                            Some(c) => Some(later(&t, &c)?),
                            None => unit(&t),
                        }};
                        tag = Some(t);
                    }} else if key == crate::Key::C {{
                        match tag.as_deref() {{
                            None => early = Some(map.next_value()?),
                            Some(t) => value = Some(match t {{
{stream}                        _ => unreachable!(),
                            }}),
                        }}
                    }} else {{
                        map.next_value::<de::IgnoredAny>()?;
                    }}
                }}
                match (tag, value) {{
                    (_, Some(v)) => Ok(v),
                    (None, _) => Err(de::Error::missing_field("t")),
                    (Some(_), None) => Err(de::Error::missing_field("c")),
                }}
            }}
        }}
        // "c" before "t" (not pandoc's order): its text waits, and is read
        // once "t" is known
        fn later<E: de::Error>(t: &str, c: &serde_json::value::RawValue) -> Result<{name}, E> {{
            Ok(match t {{
{early}                _ => unreachable!(),
            }})
        }}
        fn unit(t: &str) -> Option<{name}> {{
            match t {{
{units}                    _ => None,
            }}
        }}
        d.deserialize_map(V)
    }}
}}

"""

VISITOR_DOC = """\
/// A visitor over a document, changing it in place.
///
/// Each method's default visits the node's children (`walk_*`). Override
/// the ones for the nodes to change; call the `walk_*` function in an
/// override to visit the children too (before changing the node: bottom-up;
/// after: top-down).
///
/// ```
/// use panir::{Inline, VisitMut, walk_inline};
///
/// struct Upper;
/// impl VisitMut for Upper {
///     fn visit_inline(&mut self, x: &mut Inline) {
///         walk_inline(self, x);
///         if let Inline::Str(s) = x {
///             *s = s.to_uppercase().into();
///         }
///     }
/// }
/// ```
"""


VISIT_DOC = """\
/// A visitor over a document, reading it: `VisitMut`'s twin, for `&`
/// (nothing to copy to look through a part of a document).
///
/// Each method's default visits the node's children (`walk_*_ref`).
///
/// ```
/// use panir::{Inline, Visit, walk_inline_ref};
///
/// struct Words(usize);
/// impl Visit for Words {
///     fn visit_inline(&mut self, x: &Inline) {
///         if let Inline::Str(_) = x {
///             self.0 += 1;
///         }
///         walk_inline_ref(self, x);
///     }
/// }
/// let mut n = Words(0);
/// n.visit_inline(&Inline::Emph(vec![Inline::Str("a".into())]));
/// assert_eq!(n.0, 1);
/// ```
"""


def main() -> None:
    schema = json.loads((ROOT / "schema/pandoc-ast.json").read_text())
    OUT.write_text(Gen(schema).generate())


if __name__ == "__main__":
    main()
