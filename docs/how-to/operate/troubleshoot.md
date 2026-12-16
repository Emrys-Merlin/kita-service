# Troubleshoot

**How-to guide** — steps for one task you already know you want to do.

kita-service tells you in its Telegram chat when something goes wrong. This page says what each
message means and what to do about it.

## Find the details

The chat message is short on purpose. The full error, with its traceback, is in the log:
kita-service logs to stdout, so look wherever your service manager keeps it (for a systemd or
Quadlet unit, for example, `journalctl -u <unit>`). Search for `failed:` near the time of the
message:

```text
2026-12-14 18:00:02,113 ERROR kita_service.notify: fetch failed: list: rclone failed with exit code 3: directory not found
Traceback (most recent call last):
  …
```

Secrets in it (the bot token, passwords or tokens in rclone's output) are replaced by `***`,
as in the chat message ([logging](../../reference/cli.md#logging)).

`kita-service once` and `kita-service ingest` also print the error to stderr and exit with 1. `kita-service run` keeps
running and tries the weekly check again later ([schedule](../../reference/configuration.md#schedule)).

You get the same error at most once per ISO week; the failure keeps being logged on every
attempt. After a run that succeeds, the same error is reported again if it comes back
([details](../../reference/configuration.md#errors)).

## "Diese Woche keine neue PDF gefunden." is not an error

This notice ([`notices.nothing_new`](../../reference/configuration.md#notices)) means the
weekly check worked and found no new PDF, and nothing was posted in this ISO week, also not with
`/ingest`. Nothing is broken. If a PDF should have been found:

1. Check that it is in the base folder itself, not in a subfolder
   ([file selection](../../reference/configuration.md#file-selection)).
2. Check that its name matches `source.pattern` and that it was modified within
   `source.max_age_days`.
3. Check whether it was posted before: a file whose content was already posted, under any name,
   is skipped. `kita-service once --dry-run` lists every candidate and why it is skipped.

To post it anyway, use `kita-service once --pdf FILE` or `--force`
([CLI reference](../../reference/cli.md#once)).

## Error messages by step

An error message reads `⚠️ kita-service: STEP failed — ERROR` (with the default
[`errors.template`](../../reference/configuration.md#errors)). Find `STEP` below.

### `upload`

Ingesting a PDF failed before its post: downloading it from the chat (for
[`/ingest`](../../reference/cli.md#ingest-command)), reading the file, choosing its
[name in the base folder](../../reference/configuration.md#ingest) or uploading it.

- `telegram getFile failed …` or `telegram download failed …`: the bot could not download the
  PDF from Telegram. `file is too big`: Telegram lets a bot download at most 20 MB; put the file
  into the base folder another way. Otherwise send it again.

- `rclone not found` or `rclone failed with exit code N: …`: as for [`fetch`](#fetch) below; to
  try by hand, `rclone lsjson REMOTE:PATH` and `rclone copyto FILE REMOTE:PATH/NAME`. rclone
  also needs write access to the folder.
- `ingest.name: '…' is not a plain file name` or `ingest.name: rendering failed: …`: the name
  template gives no usable name for this file. Fix [`ingest.name`](../../reference/configuration.md#ingest)
  and check it with `kita-service check-config`.

Nothing was posted. Sending the PDF again uploads it then; if the upload had gone through and the
post failed later, the next attempt reuses that upload instead.

### `fetch`

Listing the remote folder, copying a PDF from it or reading the state database failed.

- `rclone not found`: the `rclone` binary is missing. The container image has it; outside the
  image, install it.
- `rclone failed with exit code N: …`: rclone's own message follows. Common causes: the remote
  name in `KITA_RCLONE_REMOTE` or the folder in `KITA_RCLONE_PATH` is wrong (`directory not
  found`), the network is down, or the cloud storage login has expired. Run the same command by
  hand to see more, for example `rclone lsjson --files-only REMOTE:PATH`, with the same
  `RCLONE_CONFIG`. If the login expired, reconnect the remote with `rclone config reconnect
  REMOTE:` and make sure the rclone config file is writable: rclone saves the refreshed token
  there.
- `database is locked` or another SQLite error: another process holds the state database. Make
  sure only one kita-service uses the file.

Nothing was posted for the failing file; the next attempt starts over.

### `render`

Turning the PDF's pages into images failed.

- `pdftoppm not found`: install poppler-utils (the container image has it).
- `pdftoppm failed …` or `produced no pages`: the PDF is damaged or not a PDF. Open it on a
  computer; if it is broken there too, replace it in the folder (a file replaced in place counts
  as new).
- A disk error (`No space left on device`): free space where `KITA_WORK_DIR` points.

### `stamp`

Drawing the [stamp](../../reference/configuration.md#stamp) onto the page images failed, for
example `stamp: cannot read page image …`. Usually the rendered page is damaged; try the PDF with
`kita-service once --dry-run --pdf FILE`. Switch the stamp off (`stamp.enabled = false`) to post
without it.

### `message`

The post's text could not be rendered from
[`message.template`](../../reference/configuration.md#message), for example
`message.template: the text is 1100 characters long` or `message.template: rendering failed: …`.
The template passed its checks with the example values but fails for this file (a long file
name, a branch of an `{% if %}` the examples do not take). Fix the template, check it with
`kita-service check-config`, and preview the real text with `kita-service once --dry-run`.

### `send`

The post could not be sent to Telegram, or could not be recorded.

- `cannot send the post: …`: a page or the PDF breaks one of
  [Telegram's limits](../../reference/configuration.md#telegram-calls); nothing of this post was
  sent. Lower `render.dpi` for a page that is too large. A PDF over 50 MB only fails the post
  with [`telegram.pdf_too_large`](../../reference/configuration.md#pdf-over-the-limit) set to
  `"fail"`; with `"skip"` (the default) the post goes out without it.
- `telegram METHOD failed 429: Too Many Requests (retry after N s)`: Telegram's rate limit; the
  next attempt goes through.
- `telegram METHOD failed 401` or `404`: the bot token is wrong or the bot was deleted; check
  `TELEGRAM_BOT_TOKEN`.
- `telegram METHOD failed 400: Bad Request: chat not found` or `403`: the chat is wrong or the
  bot cannot write to it; check `TELEGRAM_CHAT_ID` and send the bot a message first.
- `request failed: …`: no connection to Telegram.

Messages sent before the failure stay sent; the next attempt sends only the missing ones
([resume](../../reference/cli.md#sending)).

### `schedule`

The weekly check did not complete before its catch-up window ended, for example
`the weekly check for 2026-W50 did not complete before its catch-up window ended (2026-12-15
18:00 CET); new files are picked up by the next week's check`. Sent once per week.

- Look for an earlier error message of that week: the check kept failing in that step, and its
  section above says what to do.
- No earlier error: the service was not running during the whole window (the host was off or
  the service stopped). Nothing to fix. A new installation does not get this message for weeks
  before its first start.

The files that were not posted are posted by the next week's check. To post them now, run
`kita-service once` (for example `podman exec kita-service kita-service once`, with your
container's name).

## No message at all

If Telegram itself is the problem (no network, wrong token or chat), the error message cannot
reach you either: it is only logged (`could not send the error message`). A state database that
cannot be opened at all (`state database …`, `database schema version N is newer than
supported`) is not sent either, because kita-service cannot tell whether it reported it before;
it is only printed (exit code 1). Check the log when an expected post does not arrive.

## The bot does not answer

`/ingest`, `/check` or `/help` gets no answer at all:

1. Check that [`kita-service run`](../../reference/cli.md#run) is running and that
   [`bot.enabled`](../../reference/configuration.md#bot) is not `false`
   (`kita-service check-config` shows `Bot: on …`).
2. Check that you write from the chat in `TELEGRAM_CHAT_ID`, and that it is a numeric chat id:
   the bot answers nobody else. Its log has a line
   `ignoring update N from chat CHAT_ID: not TELEGRAM_CHAT_ID` for each message from another
   chat; compare that id with `TELEGRAM_CHAT_ID`.
3. Check that the message starts with the command: for `/ingest` as the caption of the PDF, or
   as a reply to it. Other text gets no answer on purpose.
4. Look at the log and the [health endpoint](../../reference/health-endpoint.md)
   (`kita-service health`) for `polling Telegram failed: …` or a `Telegram poll` reason:
    - `401 Unauthorized`: the bot token is wrong; check `TELEGRAM_BOT_TOKEN`.
    - `409 Conflict: terminated by other getUpdates request`: another program (a second
      kita-service with the same token, for example) reads the bot's messages. Stop it.
    - `409 Conflict: can't use getUpdates method while webhook is active`: the bot has a
      webhook; remove it (the Bot API's `deleteWebhook`), kita-service only polls.
    - `request failed: …`: no connection to Telegram; the bot retries on its own.
