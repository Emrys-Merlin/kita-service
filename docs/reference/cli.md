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
- Next to the loop, the bot reads the chat for [commands](#bot-commands) (`/ingest`, `/check`,
  `/help`, `/version`), unless [`bot.enabled`](configuration.md#bot) is `false`. An `/ingest`, a `/check` and
  the weekly check never run at the same time: one waits for the other.
- With the bot on, the folder check (weekly or `/check`) first
  [asks for a note](configuration.md#questions-for-a-note) about each new file and posts it after
  the answer, unless [`bot.ask_for_note`](configuration.md#bot) is `false`. Every tick also sends
  the reminders and the posts of questions that timed out.
- It serves the [health endpoint](health-endpoint.md) on
  [`KITA_HEALTH_PORT`](configuration.md#environment-variables) (8081; `0`: off). A port that
  cannot be opened is logged as an error, and the service runs without the endpoint.
- It logs to stdout: what it starts with (version and schedule), each check and its result,
  each command it handles, and every error with its traceback. The lines that `once` prints (`Fetched …`, `Sent …`) are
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
`once` never [asks for a note](configuration.md#questions-for-a-note): it posts right away, with
an empty `note`.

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

to stderr and exits with 1. `STEP` is `fetch`, `render`, `stamp`, `message` or `send` (`upload`
for [`ingest`](#ingest))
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
sent). While [`bot.ask_for_note`](configuration.md#bot) and `bot.enabled` are on, a line per
such file follows at the end, for the files `run`'s folder check would ask about first:
`Dry run: PATH: would ask for a note first (in run's folder check; once posts without asking)`
(not with `--force`). For a post that stopped halfway, the line before it reads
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
`document` line is left out if [`telegram.send_pdf`](configuration.md#config-file) is off. A PDF
over Telegram's limit that the post [leaves out](configuration.md#pdf-over-the-limit) is shown
with the notice that takes its place, indented, or `notice: none (the text is empty)`:

```text
album 1: pages 1-7, with caption
album 2: pages 8-14
document: skipped, KW50.pdf is 557.0 MB, over the 50.0 MB limit
notice:
  KW50 ist 557.0 MB groß – Telegram erlaubt höchstens 50.0 MB. Der Beitrag wurde ohne PDF gesendet.
caption:
  KW 50/2026
```

### `ingest`

```sh
kita-service ingest --pdf PATH [--note TEXT] [--force] [--dry-run] [--out DIR]
```

Ingest a local PDF: upload it to the base folder on the remote and send its post right away. It
is what [`/ingest`](#ingest-command) in the chat does with a PDF sent to the bot; why it exists is in
[Decisions](../explanation/decisions.md#ingesting-a-pdf-from-the-phone).

| Option | Effect |
|---|---|
| `--pdf PATH` | The PDF to ingest. Required. Its file name is the `original_name` of [`ingest.name`](configuration.md#ingest). |
| `--note TEXT` | A short text for the message: the template variable [`note`](templates.md#variables). With the default [`message.template`](configuration.md#message) the message reads `KW 51/2026 Sommerfest` for `--note Sommerfest`. Empty if not given. |
| `--force` | Upload and post again, even if this PDF was already sent. The upload gets the next free name (`…_2.pdf`), and the post is a new one. |
| `--dry-run` | Resolve the target name against the current folder listing and write the pages, the message and the plan to `--out`, as [`once --dry-run`](#the-plan-dry-run) does; upload, send and record nothing. `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are not needed. |
| `--out DIR` | Folder for the rendered pages and the message. Default `out/` with `--dry-run`, otherwise `KITA_WORK_DIR/pages/`. |

`KITA_RCLONE_REMOTE` is [required](configuration.md#environment-variables), also with
`--dry-run`; without `--dry-run`, so are `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Missing, or
with a `--pdf` file that does not exist, the command exits with 2 before it uploads anything.
The steps:

1. **Already sent?** The PDF's SHA-256 is looked up in the [state database](state-database.md).
    If a completed post of it exists (from an earlier ingest, the folder check or `once --pdf`),
    nothing is uploaded or sent; the command prints `PATH: skipped, already sent on DATE` and
    exits with 0. `--force` skips this step.
2. **Upload.** The target name is rendered from [`ingest.name`](configuration.md#ingest), for
    now in the config's timezone, with a counter on a name clash
    (`2026-KW51_Wochenplan_2.pdf`); the file is uploaded with `rclone copyto --immutable`
    directly into the base folder and the upload is recorded. It prints

    ```text
    Uploaded PATH as NAME
    ```

    If an earlier attempt uploaded the PDF but its post did not complete, the PDF is not
    uploaded again; the command prints `PATH: using the upload of DATE, NAME` instead. That
    needs the earlier upload to still be in the base folder: a file at `NAME` (ignoring
    upper/lower case) with the PDF's size. If it was deleted or moved, or another file or a
    folder took its name, the command prints `PATH: the upload of DATE, NAME, is missing`,
    uploads the PDF again — to `NAME` if it is free, else with the counter
    (`2026-KW51_Wochenplan_2.pdf`) — records the new upload and prints
    `Uploaded PATH again as NAME`.

3. **Post.** The PDF is rendered, stamped and sent exactly as [`once --pdf`](#rendering) does,
    with the note in the message, as a post with `source` = `ingest`. It prints
    `Sent NAME: N message(s)`. A post that stopped halfway is resumed.

With `--dry-run` the lines start with `Dry run: `; step 2 prints `Dry run: would upload PATH as
NAME` (`would upload PATH again as NAME` if the earlier upload is missing), with the counter
resolved against the folder as it is now.

The next folder check ([`once`](#the-folder-check), the [schedule](configuration.md#schedule))
lists the uploaded file, finds its SHA-256 already posted, records it as seen and sends nothing:
`NAME: skipped, already sent on DATE`. Other new files in the folder are still posted by it.

A failure is handled as for `once` ([Failures](#failures)), with the step `upload` for
everything up to and including the upload; the command exits with 1. A run that succeeds,
also one that finds the PDF already sent, clears open error messages like a successful `once`.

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
Telegram: page images, then the PDF (left out if over 50.0 MB); bot and chat set
errors.template (example values):
  ⚠️ kita-service: fetch failed — list: rclone failed with exit code 3: directory not found
notices.nothing_new (example values):
  Diese Woche keine neue PDF gefunden.
notices.pdf_too_large (example values):
  Wochenplan KW51 ist 557.0 MB groß – Telegram erlaubt höchstens 50.0 MB. Der Beitrag wurde ohne PDF gesendet.
Ingest: Wochenplan.pdf is stored as '2026-KW50_Wochenplan.pdf' in the base folder (a counter is added on a name clash)
Schedule: weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h, retry every 30m, tick 1m
Bot: on in run: /ingest, /check, /help, /version; long polling with timeout 50s; the folder check asks for a note first, reminds after 6h, posts without one after 12h
bot.help (example values):
  Schick mir eine PDF als Datei mit der Bildunterschrift /ingest. Ich lege sie im Ordner ab und schicke dir den Beitrag zum Weiterleiten zurück.

  /ingest Sommerfest – hängt den Text an die Nachricht an.
  /ingest force – schickt eine PDF noch einmal, die schon gesendet wurde.
  Du kannst auch mit /ingest auf eine PDF im Chat antworten.

  /check – prüft den Ordner jetzt auf neue PDFs (zum Beispiel eine PDF, die du selbst in den Ordner gelegt hast).

  Zu jeder neuen PDF im Ordner – bei /check und bei der wöchentlichen Prüfung – frage ich dich zuerst nach einer Notiz: Antworte auf die Frage mit dem Text, oder tippe auf „Ohne Notiz“. Danach schicke ich dir den Beitrag.

  /version – zeigt die laufende Version.
bot.received (example values):
  PDF erhalten, wird hochgeladen …
bot.already_sent (example values):
  Diese PDF wurde schon am 15.12.2026 gesendet. Mit /ingest force schicke ich sie noch einmal.
bot.not_a_pdf (example values):
  Bitte schick eine PDF als Datei mit der Bildunterschrift /ingest, oder antworte mit /ingest auf eine PDF im Chat.
bot.too_large (example values):
  Die Datei ist größer als 20 MB. So große Dateien kann ein Bot nicht herunterladen: Bitte lege sie auf anderem Weg in den Ordner.
bot.check_started (example values):
  Suche nach neuen Dateien …
bot.check_nothing_new (example values):
  Keine neuen Dateien.
bot.check_asked (example values):
  2 neue Dateien gefunden. Die Beiträge kommen, sobald du die Fragen dazu beantwortet hast.
bot.version (example values):
  kita-service 1.4.0
bot.note_question (example values):
  Neue Datei: Wochenplan KW51 (4 Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe auf „Ohne Notiz“.
bot.no_note_button (example values):
  Ohne Notiz
bot.no_note_toast (example values):
  Wird ohne Notiz gesendet.
bot.note_reminder (example values):
  Noch keine Antwort – ohne Notiz wird die Datei in 6 Stunden gesendet.
bot.note_too_late (example values):
  Diese Datei wurde schon gesendet.
Next scheduled check: 2026-12-20 18:00 CET
Health endpoint: port 8081, path /health
Log level: INFO
Config OK: config.toml
```

The `Source` line shows the [file selection](configuration.md#file-selection) resolved for the
current time: `any age` instead of the date if `source.max_age_days` is 0, and
`(KITA_RCLONE_REMOTE not set)` instead of the location if that variable is missing. The
`Telegram` line says whether the PDF follows the pages ([`telegram.send_pdf`](configuration.md#config-file)),
what happens to a PDF over Telegram's limit ([`telegram.pdf_too_large`](configuration.md#pdf-over-the-limit):
`left out if over 50.0 MB` or `nothing sent if it is over 50.0 MB`) and whether `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set and valid, or what is wrong with
them; it never shows the token.

The `Message` lines show [`message.template`](configuration.md#message) rendered for the current
time, with the [example values](templates.md#variables) for the file name, the page count and
the note; `(empty)` if the text is empty.

The `errors.template`, `notices.nothing_new` and `notices.pdf_too_large` lines show the
[error message](configuration.md#errors) and the [notices](configuration.md#notices) the same
way, the error message for a failed `fetch` with an example `error`, the notice for a PDF over
the limit with the example `size` `557.0 MB`. While [`bot.enabled`](configuration.md#bot) is `true`, each of the
bot's texts follows the `Bot` line, `bot.help` to `bot.note_too_late`, with the example values
for `file_name`, `pages`, `remaining` (`6 Stunden`) and `count` (`2`). Every text is printed in
full; `(empty)` means the text renders empty, which sends nothing.

The `Stamp` line is `Stamp: off` while [`stamp.enabled`](configuration.md#stamp) is `false`.
When it is on, the line lists the stamp's settings (colours as `#rrggbbaa`), and the
`Stamp text` lines show [`stamp.text`](configuration.md#stamp) for page 1, with the message
above as `caption` and the same example values.

The `Ingest` line shows [`ingest.name`](configuration.md#ingest) for an example PDF
`Wochenplan.pdf` ingested now, without a counter. If that name does not match
[`source.pattern`](configuration.md#file-selection), a warning follows (exit code still 0):

```text
Warning: the example ingest.name '2026-KW50_Wochenplan.pdf' does not match source.pattern 'Plan*.pdf': the folder check does not see ingested files
```

The `Schedule` line shows the [`[schedule]` settings](configuration.md#schedule), durations in
hours, minutes and seconds; `Next scheduled check` is the next slot after now, in the config's
timezone (a check that is due right now, within its catch-up window, is not shown). If
`source.max_age_days` is shorter than one week plus `schedule.catch_up`, a line follows:

```text
Warning: source.max_age_days (8) is shorter than one week plus schedule.catch_up (9 days): a file can age out between two weekly checks
```

The exit code stays 0. The `Bot` line is `Bot: off (run reads no commands)` while
[`bot.enabled`](configuration.md#bot) is `false`; it ends with `the folder check posts without
asking for a note` while [`bot.ask_for_note`](configuration.md#bot) is `false`. `Health endpoint` is `off` when
`KITA_HEALTH_PORT` is `0`.

### `backup`

```sh
kita-service backup DEST [--keep N]
```

Back up what kita-service cannot rebuild into a new folder in `DEST`, then delete the oldest
backups in `DEST` so that only the newest `N` are left. Needs no config file and no Telegram or
rclone settings; it reads the paths from the environment. It never changes or creates the
[state database](state-database.md) and is safe to run while [`run`](#run) runs. How to run it
daily and restore from it: [Back up and restore](../how-to/operate/backup.md).

| Option | Effect |
|---|---|
| `DEST` | The backup folder. Created if missing, and made readable by its owner only (mode `700`). |
| `--keep N` | How many backups to keep in `DEST`, the new one included; a whole number of at least 1. Default `14`. |

Each backup is a folder named after the moment in UTC, `YYYY-MM-DDTHHMMSSZ`
(`2026-12-15T223000Z`), laid out like the data volume of the container image:

| In the backup | Copied from | Notes |
|---|---|---|
| `kita-service.db` | [`KITA_DB`](configuration.md#environment-variables) (the file's own name) | A snapshot with SQLite's online backup: one committed state of the database, also while the service writes to it. The copy must pass `PRAGMA integrity_check`. A missing database is an error. |
| `rclone.conf` | `RCLONE_CONFIG` (the file's own name) | The rclone remote with the pCloud token. Skipped, with a warning on stderr, if `RCLONE_CONFIG` is not set or the file does not exist. |
| `work/notes/` | `KITA_WORK_DIR/notes/` (`work` is the folder's own name) | The PDF copies of open [questions for a note](configuration.md#questions-for-a-note) ([`pending_notes`](state-database.md#pending_notes)). Skipped if there is none. |

- **Private.** Every folder of a backup has mode `700`, every file `600`: `rclone.conf` holds a
  token.
- **All or nothing.** The backup is written to `DEST/.NAME.partial` and renamed when it is
  complete. A failed backup leaves nothing behind (a partial folder left by a killed run is
  deleted by the next one) and deletes no old backup.
- **Retention.** Only folders named like a backup count; other files and folders in `DEST` are
  left alone. A backup with the same name as an existing one (two runs in the same second) is an
  error.

It prints

```text
Backed up to /backup/2026-12-15T223000Z: kita-service.db, rclone.conf, work/notes/
Removed old backup 2026-12-01T223000Z
```

and exits with 0; with 1 if the database is missing, cannot be read or its copy fails the
integrity check, or a file cannot be written; with 2 for an invalid `--keep`.

## Logging

Every command logs to stdout, at the level `KITA_LOG_LEVEL` sets
([environment variables](configuration.md#environment-variables)). Every log line, including
exception texts and tracebacks and the lines of third-party libraries, is redacted like the
[error text](configuration.md#errors): the bot token and anything that looks like a credential
become `***`. Unlike the error text, a log line is not joined, shortened or stripped of
timestamps; only the secrets are replaced. The `STEP failed: ERROR` line on stderr is redacted
the same way.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success; for `run`: stopped by SIGTERM or SIGINT; for `health`: the service is up. |
| 1 | Runtime failure: `pdftoppm` or `rclone` is missing or failed (also for an upload), the [state database](state-database.md) cannot be opened or is newer than supported, the message is too long or fails to render for a file, a post breaks one of [Telegram's limits](configuration.md#telegram-calls), or a Telegram call failed; for `backup`: the database is missing or unreadable, its snapshot fails the integrity check, or the backup cannot be written. A failed step also sends an [error message](#failures) to the chat. For `health`: the service is down, does not answer, or its endpoint is off. |
| 2 | Configuration or usage error, for example a bad config file (including a [template](templates.md#checks-when-the-config-loads) that does not pass its checks), `KITA_RCLONE_REMOTE` not set (for `once` without `--pdf`, and for `ingest`), `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` not set (without `--dry-run`), an invalid `KITA_HEALTH_PORT`, a `--pdf` file that does not exist, `ingest` without `--pdf`, or a `backup --keep` that is not a whole number of at least 1. |

## Bot commands

While [`run`](#run) runs, the bot reads the chat for commands (unless
[`bot.enabled`](configuration.md#bot) is `false`). How to use them from a phone:
[Ingest a PDF from the phone](../how-to/operate/ingest-from-phone.md),
[Post a file you put into the folder](../how-to/operate/check-folder-now.md).

- **Only the configured chat.** The bot acts only on messages in
  [`TELEGRAM_CHAT_ID`](configuration.md#environment-variables), which must be a numeric chat id.
  A message from any other chat gets no answer; it is logged at `INFO` with its chat id, without
  its text, and not recorded.
- **Commands.** A command is a message, or the caption of a file, that starts with it:
  `/ingest`, or `/ingest@BOTNAME` (the form Telegram's command menu sends), in any upper/lower
  case. Anything else — other text, an unknown command — gets no answer.
- **Answers.** Every answer is a reply to the command, with a text from
  [`[bot]`](configuration.md#bot) (German by default). An empty text sends nothing.
- **Command menu.** At the start, `run` sets the bot's command menu (`setMyCommands`) to
  `/ingest`, `/check`, `/help` and `/version`. If that fails, it is logged and the commands work anyway.
- **Exactly once.** Every handled message (and tap on a button) is recorded in the
  [state database](state-database.md#telegram_updates), and Telegram is told to forget it; a
  restart continues after the last one.
- **Answers to a question for a note.** A text reply to a
  [question for a note](configuration.md#questions-for-a-note) is the note; a tap on its button
  ("Ohne Notiz") means none. Neither is a command; the file's post is the answer.
| Command | Effect |
|---|---|
| `/ingest [force] [NOTE]` | Upload the PDF to the base folder and send its post; as a reply to one of the bot's messages about a file, post that file again from the base folder. See [below](#ingest-command). |
| `/check` | Run the folder check now and post every new file, see [below](#check-command). |
| `/help`, `/start` | Answer with the usage text [`bot.help`](configuration.md#bot). |
| `/version` | Answer with the running version, see [below](#version-command). |

### `/ingest` {#ingest-command}

```text
/ingest [force] [NOTE]
```

The same as [`kita-service ingest`](#ingest) for a PDF in the chat. Send the PDF as a file
(a *document*, not a photo) with `/ingest` as its caption, or answer a message with a PDF in the
chat with `/ingest`.

| Argument | Effect |
|---|---|
| `force` | As the first word (any upper/lower case): upload and post again, even if this PDF was already sent, like `ingest --force`. |
| `NOTE` | The rest of the text: the template variable [`note`](templates.md#variables), like `ingest --note`. With the default [`message.template`](configuration.md#message), `/ingest Sommerfest` gives the message `KW 51/2026 Sommerfest`. |

So `/ingest Sommerfest` has a note, `/ingest force` forces without one, and
`/ingest force Sommerfest` does both. A first word `force` is never part of the note.

The bot

1. checks the file: no file, or one that is not a PDF (by its MIME type `application/pdf` or a
   name ending in `.pdf`) → answer [`bot.not_a_pdf`](configuration.md#bot), nothing else. A file
   over 20 MB (Telegram's size, `file_size`), the most a bot may download → answer
   [`bot.too_large`](configuration.md#bot), nothing else;
2. answers [`bot.received`](configuration.md#bot) (default `PDF erhalten, wird hochgeladen …`);
3. downloads the PDF to `KITA_WORK_DIR/telegram/UPDATE_ID/`, under the name it was sent with
   (folders and control characters removed); that name is the `original_name` of
   [`ingest.name`](configuration.md#ingest). The folder is deleted afterwards;
4. runs the steps of [`kita-service ingest`](#ingest): already sent? upload, post. The post (page
   album, message, PDF) goes to the chat as usual, not as a reply.

If the PDF was already sent, the bot answers [`bot.already_sent`](configuration.md#bot)
instead of posting (default `Diese PDF wurde schon am 14.12.2026 gesendet. Mit /ingest force
schicke ich sie noch einmal.`, with the date of that post).

A failure is answered with the [error message](configuration.md#errors), as a reply, even if
the same error was sent before: the step `upload` for the download and everything up to the
upload, otherwise the step of the post. The update still counts as handled; send the PDF again
to retry, which resumes a post that stopped halfway and does not upload the file a second time
(unless the earlier upload is missing from the base folder, see [`ingest`](#ingest)).

#### As a reply to the bot's message about a file {#ingest-reply}

`/ingest [force] [NOTE]` as a reply to one of the bot's own messages about a file posts that file
again, taken from the base folder, not from Telegram: the 20 MB download limit does not apply,
and nothing is uploaded ([why](../explanation/decisions.md#sending-a-file-again-from-the-chat)).
The messages that count are a [question for a note](configuration.md#questions-for-a-note), its
reminder, and every message of a post: a page image or album, the PDF, the
[notice](configuration.md#pdf-over-the-limit) in place of a PDF over the limit. The bot finds the
file by the message's ID in the [state database](state-database.md#messages). A reply to any
other message without a PDF gets [`bot.not_a_pdf`](configuration.md#bot), as before.

The bot

1. answers [`bot.resend_received`](configuration.md#bot) (default `Wird erneut gesendet …`);
2. if the file has an open question for a note (unanswered, or answered but its post failed):
   posts it now with `NOTE` from the copy kept under `KITA_WORK_DIR/notes/` (or, if that is gone,
   from the base folder) and closes the question, so it is not posted again later. An unanswered
   question loses its button. `force` is not needed: the file was never posted;
3. otherwise, if the file was posted before and `force` is not given: answers
   [`bot.already_sent`](configuration.md#bot), nothing else;
4. otherwise fetches the file from the base folder, from the path it was last known under (asked
   about, uploaded by an ingest, or seen by the folder check), and posts it with `NOTE` — with
   `force`, as a new post marked `forced`. A file at that path with other content (replaced in
   place) does not count. Neither a kept copy nor the file in the folder → answers
   [`bot.file_gone`](configuration.md#bot) (default `Die Datei ist nicht mehr im Ordner.`).

The post runs under the same lock as the weekly check and the questions, so it is never sent
twice. As with a PDF, `/ingest` never asks for a note, and a PDF over Telegram's 50 MB limit is
[left out](configuration.md#pdf-over-the-limit). A failure is answered with the error message as
a reply; a failed post of an open question is also retried by the service, like any failed
question.

### `/check` {#check-command}

```text
/check
```

Run the [folder check](#the-folder-check) now, as a text message in the chat. It is the weekly
check, started from the chat ([why](../explanation/decisions.md#checking-the-folder-now)): the
same selection ([`source.pattern`](configuration.md#file-selection),
[`source.max_age_days`](configuration.md#file-selection)), the same rules for new, seen and
already sent files, one post per new file, oldest first, each recorded. It takes no arguments;
text after the command is ignored (there is no `force`: use [`once --force`](#once) to send a
file again).

The bot first answers [`bot.check_started`](configuration.md#bot) (default `Suche nach neuen
Dateien …`) as a reply to the command, at once, every time: before the check starts, and also
while an `/ingest` or the weekly check is still running, which the check then waits for. An
empty `bot.check_started` sends no such answer. If it cannot be sent, that is logged and the
check runs anyway. What follows depends on what the check finds:

- **New files**, while [`bot.ask_for_note`](configuration.md#bot) is on (the default): one
  [question for a note](configuration.md#questions-for-a-note) per file, oldest first, then the
  answer [`bot.check_asked`](configuration.md#bot) (default `2 neue Dateien gefunden. Die Beiträge
  kommen, sobald du die Fragen dazu beantwortet hast.`). Each post follows the answer to its
  question. A file whose content already has an open question counts too, without a second
  question.
- **New files**, with `bot.ask_for_note = false`: their posts (page album, message, PDF) are the
  answer; they go to the chat as usual, not as replies.
- **Nothing new** (no new file, or only files whose content was posted before, by `/ingest`
  for example): the bot answers [`bot.check_nothing_new`](configuration.md#bot) (default
  `Keine neuen Dateien.`).
- **A failure** is answered with the [error message](configuration.md#errors), as a reply, even
  if the same error was sent before. The posts before the failure stay posted and recorded; the
  next `/check`, or the weekly check, continues with the file that failed. The update still
  counts as handled.

`/check` is not the week's scheduled check: it records nothing about the week, and it never sends
the ["nothing new" notice](configuration.md#notices). The weekly check still runs at its slot,
and skips the files `/check` already posted. `/check`, `/ingest` and the weekly check share one
lock and never run at the same time.

### `/version` {#version-command}

```text
/version
```

Answer with the version of the running service, [`bot.version`](configuration.md#bot) (default
`kita-service {{ version }}`, for example `kita-service 1.4.0`), as a reply to the command. It is
the same version as [`--version`](#global-options) and the [health endpoint](health-endpoint.md)'s
`version`: `X.Y.Z` for a release, `0.0.0+g<commit>` for a development image, shown as it is. Use
it to see from the phone whether an [automatic update](../how-to/operate/upgrade.md) has picked
up a release.

It takes no arguments; text after the command is ignored. It answers at once, also while an
`/ingest` or a check is running: it does not wait for their lock. An empty `bot.version` sends
no answer. Only the answer to `/version` may use the template variable
[`version`](templates.md#variables), so the version never ends up in a forwarded post.
