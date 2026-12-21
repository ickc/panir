# panir-rust

The optional Rust JSON codec for [panir](https://github.com/ickc/panir/tree/main/python).
Install both together with `python -m pip install "panir[rust]"`. Import
`panir` as usual. `panir.active_backend()` reports the selected codec.

This extension uses the [panir crate](https://github.com/ickc/panir/tree/main/rust)
to read and write pandoc documents. Python owns the nodes and runs the
filters. Neither pandoc nor libpandoc is required.

## Building from a checkout

From the repository root, in a Python 3.11+ virtual environment with Rust
1.97+ on the path, run the following commands.

```sh
python -m pip install ./python-rust './python[rust]' pytest
python -c 'import panir; print(panir.active_backend())'
PANIR_BACKEND=rust python -m pytest python/tests
```

The generated conversions in `src/generated.rs` connect the two generated
ASTs. Run `pixi run gen-pyo3` after a schema change. Python checks
against the same schema and package version when selecting the extension.
