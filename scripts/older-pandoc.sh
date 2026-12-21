#!/usr/bin/env bash
# Each language's filter under a given pandoc: panir reads the versions of
# pandoc-types in schema/pandoc-ast.json's "reads", and writes the one read.
#   scripts/older-pandoc.sh /path/to/pandoc
# Needs what each example needs: Python with panir, Node.js with ts/ built
# (npm run build), Julia with julia/ instantiated, cargo.
set -euo pipefail
pandoc=$1
cd "$(dirname "$0")/.."
"$pandoc" --version | head -1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/upper.py" <<'PY'
from panir import Filter, Pandoc, Str

f = Filter()
f.on(Str)(lambda s: Str(s.text.upper()))
f.on(Pandoc)(lambda d: Pandoc(*d.blocks, meta=d.meta))  # (a new document)
f.main()
PY
cargo build -q --manifest-path rust/Cargo.toml --example upper
upper=$(cargo metadata --format-version 1 --no-deps --manifest-path rust/Cargo.toml |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["target_directory"])')/debug/examples/upper
export JULIA_PROJECT=$PWD/julia
for filter in "$tmp/upper.py" "$upper" ts/examples/upper.js julia/examples/upper.jl; do
  out=$(printf -- '---\nb: x\na: y\n---\n\nsome *text*\n' | "$pandoc" --filter "$filter" -t plain)
  echo "$filter: $out"
  [ "$out" = "SOME TEXT" ]
done
