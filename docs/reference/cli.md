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

### `run`

```sh
kita-service run
```

The long-running service, and the container image's default command. It runs until it gets
SIGTERM or SIGINT, then finishes what it is doing (a check in progress, a post halfway) and exits
with 0.

- Every [`schedule.tick`](configuration.md#schedule) it looks at the config, the
  [state database](state-database.md) and the time, and runs the weekly folder check when it is
  due: the same check as [`once`](#the-folder-check) without options, one post per new file,
  oldest first. When, how often it is retried, and what happens when it is missed is described
  in [Schedule](configuration.md#schedule). Its first tick is right after the start.
- A failed check sends an [error message](#failures) and is retried; it never ends the service.
  A completed check that posted nothing sends the ["nothing new" notice](configuration.md#notices).
- It serves the [health endpoint](health-endpoint.md) on
  [`KITA_HEALTH_PORT`](configuration.md#environment-variables) (8081; `0`: off). A port that
  cannot be opened is logged as an error, and the service runs without the endpoint.
- It logs to stdout: what it starts with (version and schedule), each check and its result,
  and every error with its traceback. The lines that `once` prints (`Fetched …`, `Sent …`) are
  logged at `INFO`.

`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and `KITA_RCLONE_REMOTE` are
[required](configuration.md#environment-variables); missing, or with an invalid config, `run`
exits with 2 at once.

### `health`

```sh
kita-service health
```

Ask the running service whether it is healthy: `GET http://localhost:PORT/health`, with `PORT`
from [`KITA_HEALTH_PORT`](configuration.md#environment-variables) and without any proxy from the
environment. Needs no config file and no other variable. It prints

```text
up (HTTP 200, version 1.2.3)
  warning: weekly check for 2026-W50 failed in step fetch; retrying
```

with a `  down: REASON` line per reason and a `  warning: …` line per warning
([what they mean](health-endpoint.md)). Exit code 0 when the service is up; 1 when it is down,
does not answer within 5 seconds, answers something that is not the health JSON, or
`KITA_HEALTH_PORT` is `0` (`the health endpoint is off`). A container health check
(`HealthCmd=kita-service health`) uses it.

### `once`

```sh
kita-service once [--dry-run] [--force] [--pdf PATH] [--out DIR]
```

Run the folder check once: fetch every new file, render it and send one Telegram post per file.

| Option | Effect |
|---|---|
| `--dry-run` | Fetch and render, write the pages, the message and the plan of each post to `--out`; send nothing and record nothing. The [state database](state-database.md) is read, not written (and not created if missing). `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are not needed. |
| `--force` | Post again: every current candidate, even if it was seen or already sent (with `--pdf`: that file). Each forced send is a new post. |
| `--pdf PATH` | Post this local PDF instead of checking the remote. The remote is not contacted, and `KITA_RCLONE_REMOTE` is not needed. |
| `--out DIR` | Folder for the rendered pages and the message. Default `out/` with `--dry-run`, otherwise `KITA_WORK_DIR/pages/`. Created if missing. |

#### The folder check

Without `--pdf`, the command lists the remote folder
([`KITA_RCLONE_REMOTE`, `KITA_RCLONE_PATH`](configuration.md#environment-variables)), selects
the candidates as described in [File selection](configuration.md#file-selection), and prints
`N file(s) on the remote` (`Dry run: N file(s) on the remote` with `--dry-run`). Then, for each
candidate, oldest first, it looks the file up in the [state database](state-database.md)
(`KITA_DB`):

| The file is … | What happens | Printed |
|---|---|---|
| **seen**: the same path, size and modification time was dealt with by an earlier run | Not fetched, nothing sent. | `PATH: skipped, seen on DATE` |
| **already sent**: fetched, and a completed post with the same SHA-256 exists (an ingested file, or the same content under another name) | Recorded as seen, nothing sent. | `PATH: skipped, already sent on DATE` |
| **new** | Fetched, rendered and posted, then recorded as seen. | `Sent NAME: N message(s)` |

`DATE` is in the config's [`timezone`](configuration.md#config-file), as
`YYYY-MM-DD HH:MM TZ`; with `--dry-run` the lines start with `Dry run: ` and read `would skip`
instead of `skipped`, and nothing is recorded. A file replaced in place (same path, other size or modification time) counts as new; if its content
was posted before, it is then skipped as already sent. If no candidate was posted, the command
prints `nothing new` and exits with 0, also when no file matches the selection at all. It sends
no ["nothing new" notice](configuration.md#notices); only the scheduled weekly check does.

Each fetched file is copied into `KITA_WORK_DIR`, and the command prints

```text
Fetched PATH (SIZE bytes, modified YYYY-MM-DD HH:MM TZ)
  sha256 HEX
```

with the modification time in the config's timezone. A new file is rendered into `DIR/NAME/`,
where `NAME` is the file name without its extension. A second file with the same `NAME` in one
run gets `NAME-2`, `NAME-3`, …

With `--force`, every candidate is fetched and posted again, seen or not; each forced send is a
new post. With `--pdf`, the local file is posted the same way, with the same check against
earlier posts (`PATH: skipped, already sent on DATE` unless `--force`), but it is not recorded as
a seen remote file; its pages go straight into `DIR`.

#### Rendering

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
fetches or renders anything. Each new file is posted on its own, oldest first, right after it is
rendered: the post is checked against [Telegram's limits](configuration.md#telegram-calls) — a
failure sends nothing of that post — and then sent: the pages as album(s), then the PDF. For each
file it prints

```text
Sent NAME: N message(s)
```

The message is the caption of the very first item of the post (the first photo); an empty
message means no caption.

Every message is recorded in the [state database](state-database.md#messages) right after
Telegram confirmed it. A failure stops the command (exit code 1): the files before it stay posted
and are not sent again; the failed file stays unseen. The next run fetches it again and resumes
its post: it sends only the messages that are missing — never the caption a second time — and
prints

```text
PATH: resuming the post started on DATE, K of N step(s) already sent
```

#### Failures

When a step fails, the command logs the error with its traceback (to stdout), sends one
[error message](configuration.md#errors) to `TELEGRAM_CHAT_ID`, prints

```text
kita-service: STEP failed: ERROR
```

to stderr and exits with 1. `STEP` is `fetch`, `render`, `stamp`, `message` or `send`
([what they mean](../how-to/operate/troubleshoot.md)). The same error of the same step is sent
at most once per ISO week; a later run that fails the same way prints

```text
error message not sent: the same error was sent in 2026-W51 already
```

A run that succeeds (exit code 0) clears this, so the same error is sent again if it comes back.
If the error message itself cannot be sent, that is logged and the exit code is still 1. With
`--dry-run` nothing is sent; the message is printed instead, indented, under
`Dry run: would send the error message:`.

#### The plan (`--dry-run`)

With `--dry-run`, each file that would be posted is rendered as above and reported as
`Dry run: PATH: would post` (`would post again` with `--force` for a file that was already
sent). For a post that stopped halfway, the line before it reads
`Dry run: PATH: would resume the post started on DATE, K of N step(s) already sent`.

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
Schedule: weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h, retry every 30m, tick 1m
Next scheduled check: 2026-12-20 18:00 CET
Health endpoint: port 8081, path /health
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

The `Schedule` line shows the [`[schedule]` settings](configuration.md#schedule), durations in
hours, minutes and seconds; `Next scheduled check` is the next slot after now, in the config's
timezone (a check that is due right now, within its catch-up window, is not shown). If
`source.max_age_days` is shorter than one week plus `schedule.catch_up`, a line follows:

```text
Warning: source.max_age_days (8) is shorter than one week plus schedule.catch_up (9 days): a file can age out between two weekly checks
```

The exit code stays 0. `Health endpoint` is `off` when `KITA_HEALTH_PORT` is `0`.

### Coming later

`ingest` (upload a local PDF to pCloud and post it) arrives with
[#11](https://github.com/Emrys-Merlin/kita-service/issues/11).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success; for `run`: stopped by SIGTERM or SIGINT; for `health`: the service is up. |
| 1 | Runtime failure: `pdftoppm` or `rclone` is missing or failed, the [state database](state-database.md) cannot be opened or is newer than supported, the message is too long or fails to render for a file, a post breaks one of [Telegram's limits](configuration.md#telegram-calls), or a Telegram call failed. A failed step also sends an [error message](#failures) to the chat. For `health`: the service is down, does not answer, or its endpoint is off. |
| 2 | Configuration or usage error, for example a bad config file (including a [template](templates.md#checks-when-the-config-loads) that does not pass its checks), `KITA_RCLONE_REMOTE` not set (without `--pdf`), `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` not set (without `--dry-run`), an invalid `KITA_HEALTH_PORT`, or a `--pdf` file that does not exist. |

## Bot commands

!!! note "Not written yet"
    `/ingest` — sent as the caption of a PDF in the operator's chat — arrives with
    [#12](https://github.com/Emrys-Merlin/kita-service/issues/12).
