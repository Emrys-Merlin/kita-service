# State database

**Reference** — exact facts to look up.

The SQLite file at `KITA_DB` (see [Configuration](configuration.md#environment-variables); the
container image uses `/data/kita-service.db`) records what kita-service has seen and sent, so a
retry, a restart or a catch-up run never sends the same PDF twice and a post that failed halfway
continues where it stopped. Code: `src/kita_service/store.py`. How the folder check uses it:
[`once`](cli.md#once) and [The weekly run](../explanation/weekly-run.md).

!!! warning "Read, don't write"
    Opening the file with `sqlite3` to look is safe. Changing rows by hand is not supported:
    stop kita-service and copy the file first. To send a file again, use
    [`once --force`](cli.md#once) instead of deleting rows.

`once --dry-run` reads the database but never writes it, and does not create it if it is
missing.

## Conventions

| What | Stored as |
|---|---|
| Moment | `TEXT`, ISO 8601 in UTC (`2026-12-14T17:00:00+00:00`), so text order is time order. |
| ISO week | Two `INTEGER` columns, `iso_year` and `iso_week` (`2026`, `51`): the ISO calendar week in the config's [`timezone`](configuration.md#config-file). |
| SHA-256 | `TEXT`, 64 lowercase hex digits, of the PDF's bytes. It is the identity of a PDF. |
| Boolean | `INTEGER`, `0` or `1`. |
| Enumerations | `TEXT`, one of the values listed with the column. |

Foreign keys are on (`PRAGMA foreign_keys = ON`): `messages.post_id`, `seen_files.post_id`
and `pending_notes.post_id` refer to `posts.id`.

## Schema version

The schema version is `PRAGMA user_version`; the current one is **8**. Every command that opens
the database applies the migrations from the stored version up to its own, each in one
transaction; a new file starts at `0` and is migrated all the way. Migrations are only ever
appended, never changed.

A database whose version is newer than the code supports is refused with
`database schema version N is newer than supported (M)` (exit code 1). This is what stops an
older image after a rollback past a schema change.

| Version | Change |
|---|---|
| 1 | `posts`, `messages`, `seen_files`, `weekly_checks` |
| 2 | `error_notifications` |
| 3 | `weekly_checks.missed_reported_at` |
| 4 | `service_state` |
| 5 | `uploads` |
| 6 | `telegram_updates` |
| 7 | `pending_notes` |
| 8 | `pending_notes.reminder_message_id` |

## Tables

### `posts`

One row per post of a PDF: its page album(s), message and the PDF. A post belongs to the PDF's
SHA-256, not to a week, so several posts in one ISO week are normal. Key: `id`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `INTEGER` | no | Row ID. |
| `sha256` | `TEXT` | no | SHA-256 of the PDF. |
| `file_name` | `TEXT` | no | The PDF's file name, as it was posted (`Plan KW51.pdf`). |
| `source` | `TEXT` | no | What started the post, see below. |
| `iso_year` | `INTEGER` | no | ISO year of the week the post was started in. |
| `iso_week` | `INTEGER` | no | ISO week the post was started in. Informational and for "was anything posted this week?"; not a key. |
| `started_at` | `TEXT` | no | Moment the post was started, right before its first message. |
| `completed_at` | `TEXT` | yes | Moment its last message was sent; empty while the post is incomplete. |
| `forced` | `INTEGER` | no | `1` if it was sent with `--force`. |

`source` values:

| Value | Post |
|---|---|
| `check` | Made by the folder check (the weekly one, `once`, or `/check` in the chat), or by `once --pdf`. |
| `ingest` | A PDF the operator sent in: [`kita-service ingest`](cli.md#ingest) or `/ingest` in the chat. `file_name` is the name it was sent in with, not the name it was [uploaded](#uploads) under. |

A PDF with a completed post is not posted again, whatever its source and file name, unless
`--force` is given; each forced send is a new row. A post without `completed_at` is resumed by
the next attempt to post the same PDF: only the steps not in [`messages`](#messages) yet are sent.

### `messages`

Every sent step of a post, recorded right after Telegram confirmed it. Key: (`post_id`, `step`).

| Column | Type | Null | Meaning |
|---|---|---|---|
| `post_id` | `INTEGER` | no | The post (`posts.id`). |
| `step` | `TEXT` | no | Which message of the post, see below. |
| `message_ids` | `TEXT` | no | Telegram's message ID(s), as a JSON array (`[101, 102, 103]`; one per photo of an album). |
| `sent_at` | `TEXT` | no | Moment Telegram confirmed it. |

`step` values, in the order a post sends them:

| Value | Message |
|---|---|
| `photo` | The page image of a one-page PDF. |
| `album:1`, `album:2`, … | The page albums of a longer PDF, numbered from 1. |
| `document` | The PDF itself, if [`telegram.send_pdf`](configuration.md#config-file) is on. |
| `notice:pdf_too_large` | In place of `document`, for a PDF over Telegram's limit that was [left out](configuration.md#pdf-over-the-limit): the notice. Its `message_ids` is `[]` if [`notices.pdf_too_large`](configuration.md#notices) is empty. |

The caption goes only on the first of them, so a resumed post never repeats it.

### `seen_files`

Every remote file the folder check fetched and dealt with. A file seen before is not fetched
again. Key: (`path`, `size`, `mod_time`): the listing entry. A file replaced in place (same path,
other size or modification time) is a new entry and therefore unseen.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `path` | `TEXT` | no | Path relative to the base folder (`KITA_RCLONE_PATH`). |
| `size` | `INTEGER` | no | Size in bytes, as listed. |
| `mod_time` | `TEXT` | no | Modification time, as listed (a moment). |
| `first_seen_at` | `TEXT` | no | Moment it was first recorded. |
| `sha256` | `TEXT` | no | SHA-256 of the fetched file. |
| `outcome` | `TEXT` | no | What became of it, see below. |
| `post_id` | `INTEGER` | yes | The post it was posted as, or the earlier post it was skipped for. |

`outcome` values (more may be added later):

| Value | Meaning |
|---|---|
| `posted` | The check posted it (also with `--force`). |
| `skipped` | Not posted: a completed post with the same SHA-256 already existed, for example from `/ingest` or the same content under another name. |
| `asked` | Not posted by the check: the operator was [asked for a note](configuration.md#questions-for-a-note) first, and the post follows the answer. `post_id` stays empty; the post is in [`pending_notes`](#pending_notes), under the same `sha256`. |

A file is recorded only once its post is complete, its question is sent (or a question about
the same content is already open), or it was skipped: a file whose post or question failed
stays unseen, so the next check fetches it again and resumes the post. Files outside the
[file selection](configuration.md#file-selection), such as ones older than
`source.max_age_days`, are never recorded. `once --pdf` records no seen file.

### `weekly_checks`

The scheduled weekly folder check, one row per ISO week, so it and the "nothing new" notice
happen at most once per week. Key: (`iso_year`, `iso_week`): the week of the check's
[slot](configuration.md#schedule), which is not always the week the check runs in (a Sunday
slot's catch-up reaches into the next week). Written by `run`'s schedule and the
["nothing new" notice](configuration.md#notices); `once` does not write it.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `iso_year` | `INTEGER` | no | ISO year. |
| `iso_week` | `INTEGER` | no | ISO week. |
| `last_attempt_at` | `TEXT` | yes | Moment the check for the week was last started, whether or not it succeeded. The next attempt after a failure waits until `schedule.retry_interval` after it. |
| `completed_at` | `TEXT` | yes | Moment it completed; empty while it has not. |
| `posted` | `INTEGER` | yes | How many files the completed check posted. |
| `notice_sent_at` | `TEXT` | yes | Moment the "nothing new" notice for the week was sent; empty if not. |
| `notice_message_id` | `INTEGER` | yes | Telegram's message ID of that notice. |
| `missed_reported_at` | `TEXT` | yes | Moment the check was reported as missed: its catch-up window ended before it completed. Set once; the week's check is then neither run nor reported again. A week whose window ended before [`service_state.first_run_at`](#service_state) is never reported and gets no row. |

The notice is due once the check for the week has completed, posted nothing, no completed post
of any `source` was started in the week, and `notice_sent_at` is empty. A notice that failed to
send leaves both notice columns empty, so it is tried again.

### `error_notifications`

Every [error message](configuration.md#errors) sent to the chat, recorded right after Telegram
confirmed it. An error is not sent again while a row with the same ISO week, `step` and `error`
has no `resolved_at`. Key: `id`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `INTEGER` | no | Row ID. |
| `iso_year` | `INTEGER` | no | ISO year of the week the message was sent in. |
| `iso_week` | `INTEGER` | no | ISO week the message was sent in. |
| `step` | `TEXT` | no | The step that failed, see below. |
| `error` | `TEXT` | no | The error as it went into the message: one line, at most 300 characters, secrets and timestamps removed. |
| `sent_at` | `TEXT` | no | Moment Telegram confirmed it. |
| `message_id` | `INTEGER` | no | Telegram's message ID of the error message. |
| `reply_to` | `INTEGER` | yes | The message it answers (a bot command); empty for the run's own errors. |
| `resolved_at` | `TEXT` | yes | Moment a later run succeeded; from then on the same error is sent again. Empty while the error is open. |

`step` values: `upload`, `fetch`, `render`, `stamp`, `message`, `send`, `schedule`; what each means is in
[Troubleshoot](../how-to/operate/troubleshoot.md). More may be added later. An error message
that failed to send is not recorded. An error message that answers a command (`reply_to`) is
always sent, also when the same error is open.

### `service_state`

Facts about the service itself, in at most one row (`id` is always `1`). Written by
[`run`](cli.md#run) when it starts; `once` does not write it.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `INTEGER` | no | Always `1`. |
| `first_run_at` | `TEXT` | no | Moment `run` first started with this database. Set once, never changed. A weekly check whose catch-up window ended before it is not reported as missed: a new installation starts without an error message about the week before it. |

### `uploads`

Every PDF [ingested](configuration.md#ingest) and uploaded to the base folder, recorded right
after rclone finished. Key: `id`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `INTEGER` | no | Row ID. |
| `sha256` | `TEXT` | no | SHA-256 of the PDF. |
| `path` | `TEXT` | no | Where it was uploaded, relative to the base folder (`2026-KW51_Wochenplan.pdf`). |
| `uploaded_at` | `TEXT` | no | Moment the upload finished. |

Ingesting a PDF whose post has not completed yet (the post failed after the upload) uses the
latest row for its SHA-256 instead of uploading it again, as long as that upload is still in the
base folder (a file at `path` with the PDF's size). If it is missing, the PDF is uploaded again
([`ingest`](cli.md#ingest)) and gets a new row, which is then the latest. With `--force` the PDF
is uploaded again and gets a new row. The folder check does not use this table: it recognises an uploaded
file by its SHA-256 in [`posts`](#posts).

### `telegram_updates`

Every update from the operator's chat that the [bot](cli.md#bot-commands) got from Telegram and
handled — a command, or a message it did not act on — recorded right after it was handled. After
a restart the bot asks Telegram only for updates after the highest `update_id` here, so it never
handles one twice. Updates from other chats are ignored and not recorded. Key: `update_id`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `update_id` | `INTEGER` | no | Telegram's id of the update; ids grow. |
| `kind` | `TEXT` | no | The kind of update, as Telegram names it: `message`, or `callback_query` for a tap on a button. |
| `handled_at` | `TEXT` | no | Moment the bot finished handling it. |

An update is recorded after it was handled. If kita-service stops between the two, the update is
handled again after the restart; for `/ingest` that is harmless, because a PDF that was already
posted is recognised by its SHA-256 and answered with "already sent", and so is it for `/check`,
whose files are then seen (or already posted) and not posted again. No message texts or chat
ids are stored.

### `pending_notes`

Every file the folder check [asked a note for](configuration.md#questions-for-a-note) instead
of posting it right away (the weekly check and `/check`, while
[`bot.ask_for_note`](configuration.md#bot) is on): the question, its answer and the post. A
row is created when the file is found, before its question goes out, and is *open* until
`post_id` is set. A SHA-256 has at most one open row: the same content under a second name gets
no second question. Key: `id`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| `id` | `INTEGER` | no | Row ID; also in the button's `callback_data` (`nonote:ID`). |
| `sha256` | `TEXT` | no | SHA-256 of the PDF. |
| `remote_path` | `TEXT` | yes | The remote file it was found as, relative to the base folder. |
| `local_path` | `TEXT` | no | The copy of the PDF kept until it is posted: `KITA_WORK_DIR/notes/SHA256/NAME`. Deleted (with its folder) once the post is out. |
| `created_at` | `TEXT` | no | Moment the check found it. |
| `pages` | `INTEGER` | yes | The PDF's page count, once the question is sent. |
| `question_message_id` | `INTEGER` | yes | Telegram's message ID of the question; empty until it is sent. A text reply to this message is the note. |
| `asked_at` | `TEXT` | yes | Moment the question was sent; the reminder and the timeout count from it. Empty: not sent yet (it failed), so the loop sends it. |
| `reminded_at` | `TEXT` | yes | Moment the one reminder was sent (or was due, with an empty [`bot.note_reminder`](configuration.md#bot)). |
| `answered_at` | `TEXT` | yes | Moment of the answer or the timeout. |
| `note` | `TEXT` | yes | The note: the reply's text, trimmed; empty for `no_note` and `timeout`. |
| `outcome` | `TEXT` | yes | How the question was answered, see below; empty while it waits. Only the first answer is recorded. |
| `failed_at` | `TEXT` | yes | Moment sending the question, the reminder or the post last failed; the next attempt waits until [`schedule.retry_interval`](configuration.md#schedule) after it. Empty after a success. |
| `post_id` | `INTEGER` | yes | The post (`posts.id`) once it is out, or the earlier post of the same content if one completed in the meantime. Set: the row is done. |
| `reminder_message_id` | `INTEGER` | yes | Telegram's message ID of the reminder; empty until it is sent, with an empty [`bot.note_reminder`](configuration.md#bot), and for reminders sent before schema version 8. |

`outcome` values:

| Value | Meaning |
|---|---|
| `note` | A text reply to the question: posted with `note`. |
| `no_note` | A tap on the button: posted without a note. |
| `timeout` | No answer within [`bot.note_timeout`](configuration.md#bot): posted without a note. |

A question is sent once per row: once `asked_at` is set it is never sent again. An answer that
arrives when `outcome` is already set changes nothing: once the row is done it gets
[`bot.note_too_late`](configuration.md#bot); while it is open (its post failed and waits for the
retry) it gets [`bot.note_retry`](configuration.md#bot) and the post is tried again at once,
with the first answer's `note`.

`/ingest` as a reply to the question or the reminder (or to any message of a post, found by its
ID in [`messages`](#messages)) posts the file again from the base folder; for an open row it
posts it with the command's note and sets `post_id`. See
[`/ingest`](../how-to/operate/ingest-from-phone.md).
