# Run locally

**How-to guide** — steps for one task you already know you want to do.

Install, run the tests and checks. Nothing here needs Telegram, pCloud or secrets.

The rules for working on kita-service (one issue per PR, branches, no pushes to `main`) are in
[`CLAUDE.md`](https://github.com/Emrys-Merlin/kita-service/blob/main/CLAUDE.md), the entry point
for contributors.

## Install

You need [uv](https://docs.astral.sh/uv/) and git. Everything goes through uv; do not use pip or
an ad-hoc virtualenv.

```sh
git clone https://github.com/Emrys-Merlin/kita-service.git
cd kita-service
uv sync                   # installs Python 3.14 (from .python-version) and the dev tools
uv run prek install       # optional: run ruff and ty on every commit
```

`uv run kita-service --version` should now print a version such as `0.3.1.dev2+g390c83f1a`: it
is derived from the latest `vX.Y.Z` git tag, so a clone without tags shows a `0.1.dev`-something
version (see [Release](release.md)).

To run the real pipeline outside the container you also need `rclone` and `pdftoppm` (Debian and
Ubuntu: `apt install rclone poppler-utils`). The tests never need them.

## Run the tests and checks

These are the same commands CI runs on every PR:

```sh
uv run pytest                     # all tests, offline, a few seconds
uv run prek run --all-files       # ruff (lint + format) and ty (types)
uv run --group docs zensical build --strict    # the docs site; warnings fail
```

If `prek` reformatted files, look at the diff, stage it and run it again.

## Build the container image

```sh
podman build -f Containerfile -t kita-service .
podman run --rm kita-service --version    # 0.0.0+unknown without --build-arg VERSION=…
```
