# Run locally

**How-to guide** — steps for one task you already know you want to do.

Install, run the tests and checks. Nothing here needs Telegram or secrets; only the optional dry
run against a remote needs an rclone remote.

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

## Try a dry run

A dry run renders a PDF to page images without Telegram or secrets. It needs `pdftoppm`
(see [Install](#install)); fetching from a remote also needs `rclone`.

```sh
cp config.example.toml config.toml        # local config; every value is the default
uv run kita-service check-config          # prints the resolved settings
uv run kita-service once --dry-run --pdf some.pdf
```

The pages are in `out/`, one `page-N.jpg` per page. With `--pdf`, nothing is fetched from the
remote. Without it, the dry run lists and fetches the PDFs from an rclone remote you have set up,
named by `KITA_RCLONE_REMOTE` (and `KITA_RCLONE_PATH` for a folder on it):

```sh
KITA_RCLONE_REMOTE=myremote: KITA_RCLONE_PATH=some/folder uv run kita-service once --dry-run
```

Each fetched file's pages go into their own folder under `out/`. Options and exit codes are in the
[CLI reference](../../reference/cli.md); the config keys are in the
[configuration reference](../../reference/configuration.md).

## Run the service

`kita-service run` has no dry run: it sends to Telegram whenever the weekly check is due. Run it
only with a test bot and chat, a test folder, and a state database of its own:

```sh
KITA_DB=dev.db KITA_RCLONE_REMOTE=myremote: KITA_RCLONE_PATH=test-folder \
  TELEGRAM_BOT_TOKEN=… TELEGRAM_CHAT_ID=… uv run kita-service run
uv run kita-service health                # in a second terminal
```

To make the check due right away, set `[schedule]` in your `config.toml` to a slot a few minutes
ago. Stop the service with Ctrl+C.

## Build the container image

```sh
podman build -f Containerfile -t kita-service .
podman run --rm kita-service --version    # 0.0.0+unknown without --build-arg VERSION=…
```
