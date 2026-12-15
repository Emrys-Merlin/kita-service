# Post a file you put into the folder

**How-to guide** — steps for one task you already know you want to do.

You put a PDF into the base folder yourself (with the pCloud app on the phone, for example), or
something synced it in, and you want its post now instead of at the next weekly check. Send
`/check` to the bot: it runs the folder check at once, asks you for a note about each new file,
and sends its post once you answered. Why this works the way it does:
[Decisions](../../explanation/decisions.md#checking-the-folder-now).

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
2. In the chat with the bot, send `/check` (or pick it from the command menu). The bot
   answers `Suche nach neuen Dateien …` at once, then runs the check. If an `/ingest` or the
   weekly check is still running, the check waits for it, which can take a minute; the answer
   shows that the bot got the command.

## Answer the question for a note

The weekly check asks the same questions, so this section also applies to the files it finds.
For each new file, oldest first, the bot sends a photo of page 1 (with the stamp, if it is on)
and the caption

```text
Neue Datei: Wochenplan KW51 (4 Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe auf „Ohne Notiz“.
```

with one button below it, **Ohne Notiz**. Answer each question in one of two ways:

- **With a note:** swipe the question to the left (or long-press it and choose *Reply*), type
  the note — `Sommerfest`, say — and send it. It has to be a reply to the question, not a plain
  message. The post follows at once, its message with the note: `KW 51/2026 Sommerfest`.
- **Without a note:** tap **Ohne Notiz**. Telegram shows `Wird ohne Notiz gesendet.` for a
  moment, and the post follows.

After the answer the button disappears from the question. Only the first answer counts: a
second one gets `Diese Datei wurde schon gesendet.` and changes nothing, so a typo in a note
cannot be fixed by answering again.

No time to answer? Then do nothing: after 6 hours the bot reminds you once
(`Noch keine Antwort – ohne Notiz wird die Datei in 6 Stunden gesendet.`, as a reply to the
question), and after 12 hours it posts the file without a note. Both times, and whether the bot
asks at all, are [settings](../../reference/configuration.md#questions-for-a-note).

## Read the answers

The texts below are the defaults; your
[`[bot]` config](../../reference/configuration.md#bot) may say something else.

| Answer | Meaning | What to do |
|---|---|---|
| `Suche nach neuen Dateien …` | The bot got the command; the check starts now, or as soon as a running job is done. | Wait for one of the answers below. |
| one question per new file, then `2 neue Dateien gefunden. Die Beiträge kommen, sobald du die Fragen dazu beantwortet hast.` | The check found new files. | [Answer each question](#answer-the-question-for-a-note), then forward the posts. |
| one post (page images, message, PDF) per new file, oldest first | Done, without questions: [`bot.ask_for_note`](../../reference/configuration.md#bot) is `false`. | Forward the posts. |
| `Keine neuen Dateien.` | The check found nothing to post: no new file, or only files that were posted before (by `/ingest`, for example). | Check that the file is in the base folder, matches `source.pattern` and is not older than [`source.max_age_days`](../../reference/configuration.md#file-selection), then send `/check` again. A file that was posted before is not posted again; use `kita-service once --force` for that. |
| `⚠️ kita-service: STEP failed — …` | Something went wrong. The questions and posts sent before the failure stay sent. | Look up the step in [Troubleshoot](troubleshoot.md#error-messages-by-step), then send `/check` again: it continues with the file that failed. A failed post after your answer (the error is a reply to the question) is retried by the bot on its own, after [`schedule.retry_interval`](../../reference/configuration.md#schedule). |
| no answer at all (not even `Suche nach neuen Dateien …`) | The bot did not get or did not accept the message. | See [The bot does not answer](troubleshoot.md#the-bot-does-not-answer). |

`/check` does not replace the weekly check: that still runs at its slot, and asks only about
what `/check` has not found yet.

All details of the command: [Bot commands](../../reference/cli.md#check-command).
