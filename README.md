# panir

pandoc's intermediate representation (pan + IR): the document AST every
pandoc reader produces and every writer consumes, for other languages, generated from
[pandoc-types](https://github.com/jgm/pandoc-types) rather than written by
hand: types, pandoc's JSON encoding, checks with useful errors, and filters.

It needs neither pandoc nor [libpandoc](https://github.com/ickc/libpandoc):
a filter written with it runs under `pandoc --filter`, and in-process with
libpandoc's bindings, unchanged.

| language | status | package |
|---|---|---|
| Python | alpha | [`python/`](python/): `panir` on PyPI (not yet published) |
| Rust | alpha | [`rust/`](rust/): crate `panir` |
| TypeScript | alpha | [`ts/`](ts/): npm `panir`, browser and Node.js |
| Julia | alpha | [`julia/`](julia/): `Panir.jl` |

Alpha: complete, and tested against pandoc in every language, but its API may
still change ([versions](#versions)).

Python also has an [optional Rust JSON codec](python-rust/). Install
`panir[rust]` for the same Python nodes and filters with native document
reading and writing. See [choosing a codec](python/README.md#choosing-a-json-codec).

Each follows its language's idioms, from the same schema:

| | nodes | wrong value | filter |
|---|---|---|---|
| Python | a class per constructor, checked fields and lists | `ASTTypeError` where it happens | `@f.on(Header)` functions |
| Rust | enums, structs with named fields | doesn't compile | a `Filter` trait (Lua's functions); `VisitMut` |
| TypeScript | plain objects, discriminated by `t` | `ASTTypeError` from constructors and `serialize` | `{ Header(h) {...} }`, as Lua filters |
| Julia | a struct per constructor, abstract type per sum | Julia's own `MethodError` | a method per node type |

Every one of them runs as `pandoc --filter`, and runs filters as pandoc runs
Lua filters, in the three orders filter frameworks use: typewise (Lua's
default), top-down (Lua's option, pandocfilters), bottom-up (panflute).

## How it stays in sync with pandoc

```
pandoc-types ──(haskell/, Template Haskell)──> schema/reified.json
             ──(QuickCheck, pandoc-types' own)─> corpus/arbitrary.jsonl
schema/reified.json ──(tools/derive.py)──> schema/pandoc-ast.json, corpus/invalid.jsonl
schema/pandoc-ast.json ──(tools/gen_<language>.py)──> each language's declarations
```

- **`schema/reified.json`**: pandoc-types' declarations, read at compile time
  from pandoc-types itself. An unknown kind of type stops the build.
- **`schema/pandoc-ast.json`**: what every binding generates from. It adds
  what the declarations don't say, decided once for all languages: field
  names (pandoc-types' record names, or named after their types; most are
  pandoc's Lua API's, and each README lists those that are not), how each
  type is encoded in JSON, defaults, which field constructors take as
  varargs. `tools/derive.py` documents the rules, and fails rather than
  guesses when pandoc-types changes beyond them.
- **The corpus** is the contract. `arbitrary.jsonl` holds random documents
  that pandoc-types' own aeson instances encoded, covering every
  constructor; every binding must decode and re-encode each one unchanged.
  `invalid.jsonl` holds documents each binding must reject, each with the
  path of the offending value (in field names, and in the JSON), which the
  binding must report. `pandoc.jsonl`
  is pandoc's own output for `corpus/*.md`.
- **Filters are checked against pandoc's Lua filters.** Each
  `corpus/filters/NAME.lua` is a scenario (replacing, splicing, typewise
  and topdown order, list functions, skipping children...), and
  `filters.jsonl` holds what pandoc made of a document with it
  (`scripts/filters-corpus.sh`). Each binding writes the scenario as its
  own filter, which must make exactly the same document. Scenarios marked
  stateless must also make it bottom-up, an order pandoc's Lua lacks. So
  far: TypeScript, Python, Julia and Rust.
- **A code block's YAML header** (`yaml_block`, for a filter's options):
  `yaml-blocks.jsonl` holds texts, the header and data every language
  must split them into, and pandoc's verdict on each read as a document
  (`scripts/yaml-blocks-corpus.py`, which fails if pandoc's verdict is not
  the one the case expects).
- **Fuzzing against pandoc** ([`fuzz/`](fuzz/)): random documents, with the
  strings and numbers a binding is likely to get wrong, and random filters,
  through every language. pandoc must read each language's output as the
  document pandoc itself made, of the document alone or with the same
  filter run by its Lua. CI runs a few thousand; `fuzz/run.py --time` runs
  for as long as asked.

The contract, for every language: it reads everything pandoc writes, and
pandoc reads what it writes back to the same AST. The bytes may differ (a
number's format, the order of keys), and JSON pandoc would not write may be
refused or accepted. What a language can't hold it refuses, with the path:
in JavaScript, an integer beyond 2^53.
- **Each language** generates declarations only (classes, fields, encodings)
  and has a small hand-written, generic runtime that reads them. Nothing in a
  runtime names a pandoc type, except helpers like `stringify` (and the
  document, for its version).

When pandoc-types changes: bump `pins.env`, run `scripts/generate.sh`, and
read the diff.

## Versions

**pandoc.** Every pandoc 3: its documents are pandoc-types 1.23 (pandoc 3.0
to 3.14) or 1.24 (3.15), whose JSON is the same. A document keeps the version
it was read with (`api_version`; TypeScript `apiVersion`) and is written with
it, a filter's new document too, since a pandoc refuses one newer than its
own. A document made from nothing is 1.24: set it to `(1, 23)` to give it to
an earlier pandoc. Any other version is refused. A later pandoc-types is
added to those read if its JSON holds theirs; otherwise it takes a new minor
version of panir.

**panir.** One version for every language. While it is 0.x, a new minor
version (0.3) may break what used the last one, a patch (0.2.1) doesn't, and
[`CHANGELOG.md`](CHANGELOG.md) says what breaks. What it holds to is what
the READMEs and the public names' documentation say; names starting with an
underscore are nobody's.

## What a filter is to a host

A function of one document and its conversion. A host (pandoc, libpandoc, an
editor's preview) may run it many times on versions of one document, and
drop a result it no longer needs. So a filter

- starts from nothing at each document: its counters and tables are made or
  reset there (each language's README says how), and nothing it learned from
  the document before is needed;
- is never told what changed: it is given the whole document again, so it has
  no deletion or edit to handle.

A host that gives a filter only a part of a document must know that the
filter looks at nothing beyond it: nothing in panir says so of a filter, so
the whole document is the rule. What a filter does outside the document (a
file written, a program run) happens at every run.

## Layout

- `haskell/`: the tool that writes `reified.json` and `arbitrary.jsonl`
  (depends on pandoc-types only; builds in about a minute)
- `schema/`, `corpus/`: generated, committed; CI checks they are current
- `tools/`: `derive.py`, and a generator per language
- `fuzz/`: the fuzzer, its oracle (a Lua filter) and a driver per language
- `python/`, `rust/`, `ts/`, `julia/`: the packages

## License

BSD-3-Clause, like pandoc-types, which the schema is derived from. The
generated code depends on neither pandoc nor libpandoc (which are GPL).
