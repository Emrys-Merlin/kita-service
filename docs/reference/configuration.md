# Configuration

**Reference** — exact facts to look up.

kita-service reads its behaviour from a TOML config file and its deployment values and secrets
from environment variables.

## Config file

The path comes from `KITA_CONFIG`. In the container image it is `/config/config.toml`; outside
the image it defaults to `config.toml` in the working directory. A missing file is an error (copy
`config.example.toml`). Unknown keys and values of the wrong type are errors too, and the message
names the key (for example `render.dpii`).

`config.example.toml` shows every key with its default:

```toml
--8<-- "config.example.toml"
```

| Key | Default | Range | Meaning |
|---|---|---|---|
| `timezone` | `"Europe/Berlin"` | any IANA timezone name | The timezone the schedule is evaluated in. |
| `render.dpi` | `150` | 72–300 | Resolution the PDF pages are rendered at. |
| `render.jpeg_quality` | `90` | 1–100 | JPEG quality of the rendered pages. |
| `source.pattern` | `"*.pdf"` | non-empty glob, no `/` | Which file names in the remote folder a run considers. Matched against the name only, ignoring upper/lower case. |
| `source.max_age_days` | `14` | 0–3650 | Ignore files modified more than this many days ago. `0` means no limit. |
| `message.template` | `"KW {{ iso_week }}/{{ iso_year }}{% if note %} {{ note }}{% endif %}"` | a [template](templates.md), at most 1024 characters rendered | The post's text, see [Message](#message). |
| `telegram.send_pdf` | `true` | `true` or `false` | Send the original PDF as a document after the page images. |

`render.dpi` stops at 300 because Telegram rejects photos whose width plus height exceeds
10000 px, and it recompresses larger photos anyway, so a higher value only costs time.

### File selection

A run lists the files directly in the remote folder (`KITA_RCLONE_PATH` on `KITA_RCLONE_REMOTE`,
see [below](#environment-variables)); subfolders are not searched. A file is a candidate if its
name matches `source.pattern` (a shell-style glob: `*`, `?`, `[…]`) and it was modified at most
`source.max_age_days` days before now, measured from the current time, not from a calendar
week. Candidates are handled oldest first by modification time; files with the same time are
ordered by name. No candidate is an error (exit code 1).

The age limit keeps a first run over a folder with years of PDFs from posting all of them. Keep it
well above one week: a file uploaded just after one weekly check is already about seven days old
at the next one, more if that check runs late. A generous limit costs nothing, because a file that
was already posted is never posted again.
Which candidates are new, that is not posted by an earlier run, is decided by the state database
([#6](https://github.com/Emrys-Merlin/kita-service/issues/6)); until then a dry run handles every
candidate.

### Message

`message.template` is the text of the post: the caption of the first page image, sent as plain
text. It is a [Jinja2 template](templates.md) with all the
[shared variables](templates.md#variables), checked when the config loads; the rendered text may
have at most 1024 characters ([length limit](templates.md#length-limit)). It may be a multi-line
TOML string (`"""…"""`). An empty text means a post without a caption.

The default gives `KW 51/2026`, or `KW 51/2026 Sommerfest` when the note is `Sommerfest`.

Each later issue adds its own keys here.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `KITA_LOG_LEVEL` | `INFO` | Log level: `DEBUG`, `INFO`, `WARNING` or `ERROR` (case-insensitive). Logs go to stdout. Any other value is a configuration error (exit code 2). |
| `KITA_RCLONE_REMOTE` | *(none)* | The rclone remote with the PDFs, as rclone writes it, for example `pcloud:`. Required to fetch from the remote; missing, it is a configuration error (exit code 2) unless `once --pdf` is given. The prefix is `KITA_` because rclone reads `RCLONE_*` variables as its own flags. |
| `KITA_RCLONE_PATH` | empty | The base folder on the remote, for example `Kita/Plan`. Empty means the remote's root. Leading and trailing `/` are ignored. |
| `KITA_WORK_DIR` | `kita-service/work` in the system temp folder | Where fetched PDFs are copied, and where `once` without `--dry-run` renders the pages (`KITA_WORK_DIR/pages/`). The container image sets it ([below](#environment-variables-set-by-the-container-image)). |
| `TELEGRAM_BOT_TOKEN` | *(none)* | The bot's token from @BotFather (`123456:ABC…`). Required to send; `once --dry-run` and `check-config` work without it. Missing or malformed, it is a configuration error (exit code 2). It is never printed or logged. |
| `TELEGRAM_CHAT_ID` | *(none)* | The chat the posts go to: a numeric chat ID (`123456789`, negative for groups) or `@channelname`. Required to send, like `TELEGRAM_BOT_TOKEN`. |

## Environment variables set by the container image

These have defaults in the `Containerfile`; override them only if you mount things elsewhere.

| Variable | Default in the image | Meaning |
|---|---|---|
| `KITA_CONFIG` | `/config/config.toml` | Path of the TOML config file. |
| `KITA_DB` | `/data/kita-service.db` | Path of the state database. |
| `KITA_WORK_DIR` | `/data/work` | Where fetched PDFs and rendered pages are kept during a run. |
| `RCLONE_CONFIG` | `/data/rclone.conf` | rclone's own variable: its config file, with the pCloud token. Must be writable — rclone rewrites it when it refreshes the token — so never mount it read-only. |

## rclone calls

kita-service runs the `rclone` binary with the environment above; with `ROOT` the remote and base
folder (`pcloud:` + `Kita/Plan` → `pcloud:Kita/Plan`):

| Step | Command |
|---|---|
| List | `rclone lsjson --files-only ROOT` |
| Fetch | `rclone copyto ROOT/FILE WORK_DIR/FILE` |

A non-zero exit fails the run with rclone's error message (exit code 1); so does a missing
`rclone` binary. A fetched file's identity is the SHA-256 of its bytes, whatever hashes the remote
supports.

## Telegram calls

kita-service calls the [Bot API](https://core.telegram.org/bots/api) at `api.telegram.org` with
plain HTTPS requests, as multipart uploads. One post is, in this order:

| Pages | Messages |
|---|---|
| 1 | `sendPhoto` with the caption |
| 2–10 | one `sendMediaGroup` (album), the caption on the first photo |
| more than 10 | `ceil(pages / 10)` albums of near-equal size, larger ones first (11 → 6 + 5, 21 → 7 + 7 + 7), so no album has a single photo; the caption only on the very first photo |

Then, if [`telegram.send_pdf`](#config-file) is on, the PDF follows with `sendDocument`. Albums
cannot mix photos and documents, so the PDF is always its own message.

Before anything is sent, every post of the run is checked against Telegram's limits. If one
fails, the run fails with exit code 1, names each problem and sends nothing — no file of the run,
not just the one that failed:

| What | Limit |
|---|---|
| Caption | at most 1024 characters (counted as Telegram does, in UTF-16 code units: an emoji can count as 2) |
| Page image | at most 10 MB (10,000,000 bytes); width + height at most 10000 px; the longer side at most 20 times the shorter |
| PDF (with `send_pdf`) | at most 50 MB (50,000,000 bytes) |

Pages are not resized to fit; lower [`render.dpi`](#config-file) instead. An error from Telegram
(for example `429 Too Many Requests`, with its `retry after N s`) fails the run with exit code 1;
messages sent before it stay sent.
