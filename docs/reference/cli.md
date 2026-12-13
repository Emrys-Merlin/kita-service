# CLI

**Reference** — exact facts to look up.

The `kita-service` command. In the container image it is the entrypoint, so
`podman run … ghcr.io/emrys-merlin/kita-service:0 --version` runs `kita-service --version`.

## Global options

| Option | Effect |
|---|---|
| `--help` | Print the usage and exit with 0. |
| `--version` | Print the version (`X.Y.Z` for a release) and exit with 0. CI smoke-tests it against the release version. |

Without a command, `kita-service` prints its usage and exits with 2.

## Commands

### `once`

```sh
kita-service once [--dry-run] [--pdf PATH] [--out DIR]
```

Run the pipeline once: fetch, render and send one Telegram post per file.

| Option | Effect |
|---|---|
| `--dry-run` | Fetch and render, write the pages, the message and the plan of the post to `--out`; send nothing and record nothing. `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are not needed. |
| `--pdf PATH` | Use this local PDF instead of fetching from the remote. The remote is not contacted, and `KITA_RCLONE_REMOTE` is not needed. |
| `--out DIR` | Folder for the rendered pages and the message. Default `out/` with `--dry-run`, otherwise `KITA_WORK_DIR/pages/`. Created if missing. |

Without `--pdf`, the command lists the remote folder
([`KITA_RCLONE_REMOTE`, `KITA_RCLONE_PATH`](configuration.md#environment-variables)), selects
the candidates as described in [File selection](configuration.md#file-selection), and prints
`N file(s) on the remote` (`Dry run: N file(s) on the remote` with `--dry-run`). For each
candidate, oldest first, it copies the file into `KITA_WORK_DIR` and prints

```text
Fetched PATH (SIZE bytes, modified YYYY-MM-DD HH:MM TZ)
  sha256 HEX
```

with the modification time in the config's [`timezone`](configuration.md#config-file), then
renders it into `DIR/NAME/`, where `NAME` is the file name without its extension. A second file
with the same `NAME` in one run gets `NAME-2`, `NAME-3`, … No candidate fails with
`no file matching '*.pdf' modified in the last 14 day(s) on the remote` (with the configured
pattern and age) and exit code 1. With `--pdf`, the pages go straight into `DIR`.

Before rendering into a folder, `page-*.jpg` files already in it are removed; other files stay.
The pages are written as `page-N.jpg` in page order, and the command prints their names. pdftoppm
pads the number to the width of the page count (`page-01.jpg` … `page-12.jpg` for 12 pages).
Rendering is set by [`render.dpi` and `render.jpeg_quality`](configuration.md#config-file).

After the pages, with or without `--dry-run`, the [message](configuration.md#message) is rendered
for that file (its name without the extension, its page count, the current time, an empty note),
written to `message.txt` in the same folder and printed, indented by two spaces:

```text
Message (out/message.txt):
  KW 51/2026
```

A `message.txt` from an earlier run is removed first. A message longer than 1024 characters, or a
template that fails on these values, fails the run with an error naming `message.template`
(exit code 1), and no `message.txt` is written.

If the [stamp](configuration.md#stamp) is on, the page images are stamped next, in place, so the
files in the folder (and, with `--dry-run`, the ones you look at) are the ones that are sent. The
command prints `stamped N page(s)` (`Dry run: stamped N page(s)` with `--dry-run`); a page whose
stamp text is empty is left as it is. A page image that cannot be read fails the run with
`stamp: cannot read page image …` (exit code 1). With the stamp off, the page files are not
touched.

#### Sending

Without `--dry-run`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are
[required](configuration.md#environment-variables); missing, the command exits with 2 before it
fetches or renders anything. After rendering every file, it checks all posts against
[Telegram's limits](configuration.md#telegram-calls) — one failure sends nothing at all — and then
sends one post per file, oldest first: the pages as album(s), then the PDF. For each file it
prints

```text
Sent NAME: N message(s)
```

The message is the caption of the very first item of the post (the first photo); an empty
message means no caption.

!!! warning "Sends again on every call"
    `once` does not remember what it sent yet. Each call without `--dry-run` sends a post for
    **every** candidate on the remote (or for `--pdf`), even if the same file was posted before.
    Skipping files that were already posted arrives with
    [#6](https://github.com/Emrys-Merlin/kita-service/issues/6).

#### The plan (`--dry-run`)

With `--dry-run`, next to the pages of each file the command writes `plan.txt`, the messages the
post would be, one line each, then the caption, and prints it under
`Dry run: plan (DIR/plan.txt):`, indented like the message. A `plan.txt` from an earlier run is
removed first. For an 11-page PDF:

```text
album 1: pages 1-6, with caption
album 2: pages 7-11
document: KW50.pdf
caption:
  KW 50/2026
```

The message that carries the caption ends with `, with caption`; the caption follows at the end,
indented, or `caption: none` if the message is empty. A one-page PDF is `photo: page 1`; the
`document` line is left out if [`telegram.send_pdf`](configuration.md#config-file) is off.

### `check-config`

```sh
kita-service check-config
```

Load the [config file](configuration.md#config-file) and print the resolved settings, then
`Config OK`. Exits with 2 if the config is invalid. rclone is not called.

```text
Config file: config.toml
Timezone: Europe/Berlin
Render: 150 dpi, JPEG quality 90
Source: files matching '*.pdf' in pcloud:Kita/Plan, modified since 2026-11-28 18:00 CET (14 day(s))
Message (example values):
  KW 50/2026 Sommerfest
Stamp: on, first page, top-right, font size 0.025 and margin 0.015 of the page height, bundled font, colour #000000ff on #ffffffcc
Stamp text (example values, page 1):
  KW 50/2026 Sommerfest
Telegram: page images, then the PDF; bot and chat set
Log level: INFO
Config OK: config.toml
```

The `Source` line shows the [file selection](configuration.md#file-selection) resolved for the
current time: `any age` instead of the date if `source.max_age_days` is 0, and
`(KITA_RCLONE_REMOTE not set)` instead of the location if that variable is missing. The
`Telegram` line says whether the PDF follows the pages ([`telegram.send_pdf`](configuration.md#config-file))
and whether `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set and valid, or what is wrong with
them; it never shows the token.

The `Message` lines show [`message.template`](configuration.md#message) rendered for the current
time, with the [example values](templates.md#variables) for the file name, the page count and
the note; `(empty)` if the text is empty.

The `Stamp` line is `Stamp: off` while [`stamp.enabled`](configuration.md#stamp) is `false`.
When it is on, the line lists the stamp's settings (colours as `#rrggbbaa`), and the
`Stamp text` lines show [`stamp.text`](configuration.md#stamp) for page 1, with the message
above as `caption` and the same example values.

### Coming later

`run` (the long-running service) and `health` arrive with
[#8](https://github.com/Emrys-Merlin/kita-service/issues/8), `ingest` (upload a local PDF to
pCloud and post it) with [#11](https://github.com/Emrys-Merlin/kita-service/issues/11).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. |
| 1 | Runtime failure: `pdftoppm` or `rclone` is missing or failed, no file on the remote matches the [file selection](configuration.md#file-selection), the message is too long or fails to render for a file, a post breaks one of [Telegram's limits](configuration.md#telegram-calls), or a Telegram call failed. |
| 2 | Configuration or usage error, for example a bad config file (including a [template](templates.md#checks-when-the-config-loads) that does not pass its checks), `KITA_RCLONE_REMOTE` not set (without `--pdf`), `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` not set (without `--dry-run`), or a `--pdf` file that does not exist. |

## Bot commands

!!! note "Not written yet"
    `/ingest` — sent as the caption of a PDF in the operator's chat — arrives with
    [#12](https://github.com/Emrys-Merlin/kita-service/issues/12).
