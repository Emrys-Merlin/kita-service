# Post a file you put into the folder

**How-to guide** — steps for one task you already know you want to do.

You put a PDF into the base folder yourself (with the pCloud app on the phone, for example), or
something synced it in, and you want its post now instead of at the next weekly check. Send
`/check` to the bot: it runs the folder check at once and sends one post per new file. Why this
works the way it does: [Decisions](../../explanation/decisions.md#checking-the-folder-now).

You need `kita-service run` running with the bot on (the default,
[`bot.enabled`](../../reference/configuration.md#bot)), and the chat with the bot that
`TELEGRAM_CHAT_ID` names. The bot answers nobody else.

The PDF is on your phone as a file? Then [`/ingest`](ingest-from-phone.md) is the shorter way: it
uploads the file and posts it in one step. Do not send a file with `/ingest` that is already in
the folder: it would be stored a second time, under a name with a counter.

## Run the check

1. Put the PDF into the base folder (`KITA_RCLONE_PATH`), not into a subfolder, and wait until
   the upload is finished. Its name has to match
   [`source.pattern`](../../reference/configuration.md#file-selection).
2. In the chat with the bot, send `/check` (or pick it from the command menu).

## Read the answers

The texts below are the defaults; your
[`[bot]` config](../../reference/configuration.md#bot) may say something else.

| Answer | Meaning | What to do |
|---|---|---|
| one post (page images, message, PDF) per new file, oldest first | Done. | Forward the posts. |
| `Keine neuen Dateien.` | The check found nothing to post: no new file, or only files that were posted before (by `/ingest`, for example). | Check that the file is in the base folder, matches `source.pattern` and is not older than [`source.max_age_days`](../../reference/configuration.md#file-selection), then send `/check` again. A file that was posted before is not posted again; use `kita-service once --force` for that. |
| `⚠️ kita-service: STEP failed — …` | Something went wrong. The posts sent before the failure stay sent. | Look up the step in [Troubleshoot](troubleshoot.md#error-messages-by-step), then send `/check` again: it continues with the file that failed. |
| no answer at all | The bot did not get or did not accept the message. | See [The bot does not answer](troubleshoot.md#the-bot-does-not-answer). |

`/check` does not replace the weekly check: that still runs at its slot, and posts only what
`/check` has not posted yet.

All details of the command: [Bot commands](../../reference/cli.md#check-command).
