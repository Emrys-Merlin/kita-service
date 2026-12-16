# Ingest a PDF from the phone

**How-to guide** — steps for one task you already know you want to do.

The weekly PDF has reached your phone (as an e-mail attachment or in a chat) and you want it in
the base folder and posted. Send it to the bot with `/ingest`; you get the post back in the same
chat, ready to forward. Why this works the way it does:
[Decisions](../../explanation/decisions.md#ingesting-a-pdf-from-the-phone).

You need `kita-service run` running with the bot on (the default,
[`bot.enabled`](../../reference/configuration.md#bot)), and the chat with the bot that
`TELEGRAM_CHAT_ID` names. The bot answers nobody else.

## Send the PDF

1. In the app the PDF is in, share it to Telegram and pick the chat with the bot. Send it as a
   **file**, not as a photo or an image.
2. Before sending, write `/ingest` as the caption (the text that goes with the file). To add a
   short text to the post's message, write it after the command: `/ingest Sommerfest`.
3. Send.

The PDF is already in the chat without the command? Answer that message (swipe it, or long-press
and *Reply*) with `/ingest`, or `/ingest Sommerfest`.

## Read the answers

The bot answers as a reply to your command. The texts below are the defaults; your
[`[bot]` config](../../reference/configuration.md#bot) may say something else.

| Answer | Meaning | What to do |
|---|---|---|
| `PDF erhalten, wird hochgeladen …`, then the post (page images, message, PDF) | Done: the PDF is in the base folder and the post is in the chat. | Forward the post. |
| `Diese PDF wurde schon am DATE gesendet. …` | This exact PDF was posted on that day (by an earlier `/ingest` or the weekly check). Nothing was uploaded or sent. | Forward the earlier post, or send again with `/ingest force` to get a new one. |
| `Bitte schick eine PDF als Datei …` | There was no file, or the file is not a PDF. | Send the PDF as a file, with `/ingest` as its caption. |
| `Die Datei ist größer als 20 MB. …` | A bot may only download files of up to 20 MB. | Put the PDF into the base folder another way (the pCloud app, for example); the [weekly check](../../explanation/weekly-run.md) or `kita-service once` posts it. |
| `⚠️ kita-service: STEP failed — …` | Something went wrong. | Look up the step in [Troubleshoot](troubleshoot.md#error-messages-by-step), then send the PDF again: a post that stopped halfway continues, and the file is not uploaded twice. |
| no answer at all | The bot did not get or did not accept the message. | See [The bot does not answer](troubleshoot.md#the-bot-does-not-answer). |

## Send a PDF again

To post a PDF that was already sent once more — say the first post was deleted — send it with
`/ingest force`, or `/ingest force Sommerfest` with a text. It is uploaded again, under the next
free name (`…_2.pdf`), and posted as a new post.

## Send a file from the folder again

For a file that is in the base folder already — one the weekly check or `/check` found, or one
you ingested before — you do not need the PDF on the phone, and its size does not matter (the
bot takes it from the folder, not from Telegram). Answer one of the bot's messages about that
file with `/ingest force`, or `/ingest force Sommerfest` with a text:

- the question for a note, or its reminder;
- any message of its post: a page image, the PDF, or the notice that the PDF was left out.

The bot answers `PDF erhalten, wird hochgeladen …` and sends the post again. Nothing is uploaded.

- The file still waits for its post — its question is unanswered, or the post failed? Answer
  with `/ingest Sommerfest` (no `force` needed): it is posted now with that text, and not again
  later.
- Without `force`, a file that was posted gets `Diese PDF wurde schon am DATE gesendet. …`.
- `Die Datei ist nicht mehr im Ordner.`: the file was deleted, moved or replaced in the base
  folder since. Put it back, or send it to the bot as a PDF.

A post that failed is also tried again when you simply answer its question once more: the bot
answers `Der Beitrag ist noch nicht raus – ich versuche es jetzt noch einmal.` and posts with
the note of your first answer.

All options of the command: [Bot commands](../../reference/cli.md#ingest-command) and
[as a reply](../../reference/cli.md#ingest-reply).
