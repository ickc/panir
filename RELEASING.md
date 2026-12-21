# Releasing panir

One version for every language, SemVer, and plain: `0.2.0`, not
`0.2.0-alpha.1`. That it is an alpha is said in the README and PyPI's
classifier: Julia's General registry doesn't merge a prerelease by itself,
and Python's `>=0.2` doesn't accept `0.2.0a1`. `scripts/version.py` prints
it, fails if the packages disagree, and sets it everywhere.

A break takes a new minor version while it is 0.x (`README.md`, "Versions"),
with its entry in `CHANGELOG.md`.

CI checks the Python distributions with `twine check`, installs and imports
the npm tarball and runs `cargo publish --dry-run`. The reusable Python job
tests the pure package, then installs `panir[rust]` from local wheels on
each platform. A release runs all of CI first, and publishes nowhere unless
it passes; its Python job supplies the tested `panir-rust` wheels and source
distribution to PyPI before `panir` is published.

## One-time setup (needs the accounts)

Each registry trusts `.github/workflows/release.yml` in `ickc/panir`
(trusted publishing, OpenID Connect), so no token is stored anywhere. In
the repository's settings, create the environments `pypi`, `pypi-rust`,
`npm` and `crates` (optionally with required reviewers, to approve each
release).

- **PyPI** (not set up yet): at pypi.org, "Publishing", add a pending
  trusted publisher for **each** of `panir` (environment `pypi`) and
  `panir-rust` (environment `pypi-rust`), both with owner `ickc`,
  repository `panir`, workflow `release.yml`. The environments differ
  because PyPI refuses two pending publishers with the same values.
- **npm:** the name `panir` is free (2026-09-28). npm's trusted publishing
  needs the package to exist: publish once by hand (`cd ts && npm publish
  --access public`, which builds it first), then in the package's
  settings add a trusted publisher: GitHub Actions, `ickc/panir`,
  `release.yml`, environment `npm`.
- **crates.io:** likewise the first publish by hand (`cd rust && cargo
  publish`, with a token from crates.io), then in the crate's settings,
  "Trusted Publishing": `ickc/panir`, `release.yml`, environment `crates`.
- **Julia (General registry):** install the JuliaRegistrator GitHub app on
  `ickc/panir` (and TagBot, if wanted). `Panir` is free (2026-09-28).
- **conda (prefix.dev):** `python/recipe/` builds and passes its tests
  locally; publishing it is not automated yet.

## Each release

1. `python3 scripts/version.py 0.2.0` (none skipped after the first:
   Julia's registry wants each step to be +1), its entry in `CHANGELOG.md`
   (what dependants get, what breaks), commit, push; wait for CI.
2. `git tag v0.2.0 && git push origin v0.2.0`. The release workflow checks
   that the tag is the packages' version, runs CI, publishes to PyPI, npm
   and crates.io, then makes a GitHub release. A registry that already has
   the version (published by hand, or by a run that failed later) is left.
3. Julia: comment `@JuliaRegistrator register subdir=julia` on the tagged
   commit.
