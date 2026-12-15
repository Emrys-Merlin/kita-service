# The weekly run

**Explanation** — background and reasons, not steps.

One run turns every new PDF in the pCloud folder into one Telegram post each. The steps below are
the plan the MVP issues implement; each step links to its reference page once it exists.

```mermaid
flowchart TD
  due{Due? config + state + now} -- no --> wait[Wait for the next tick]
  due -- yes --> fetch[1. List the folder, fetch every<br>unseen PDF with rclone]
  fetch --> any{Any new file?}
  any -- no --> ingested{Something ingested<br>this week?}
  ingested -- yes --> done[Nothing to do]
  ingested -- no --> notice[Short notice to the chat]
  any -- "yes: for each file, oldest first" --> seen{Already sent?<br>source hash in state}
  seen -- yes --> skip[Skip it]
  seen -- no --> render[2. Render pages: pdftoppm, one JPEG per page]
  render --> stamp[3. Stamp, optional: text overlay with Pillow]
  stamp --> text[4. Render the message template]
  text --> send[5. Send: albums of up to 10 images,<br>message as caption, then the PDF]
  send --> record[6. Record every sent message]
  fetch -. failure .-> error[7. Log, short error message to the chat<br>once per week and error, retry later]
  render -. failure .-> error
  stamp -. failure .-> error
  text -. failure .-> error
  send -. failure .-> error
```

1. **Fetch.** rclone lists the configured folder and copies every new file into a work folder.
   "New" means two things: the file matches the name pattern and was modified within the age
   limit ([file selection](../reference/configuration.md#file-selection)), and no earlier check
   has seen it — the same path with the same size and modification time. Old files in an archive
   are never candidates, so a first run does not flood the chat; a file that was replaced in place
   is new again. Each new file becomes its own post, oldest first, so two PDFs in one week give two
   posts. A file whose SHA-256 was already posted — an ingested one, or the same content under
   another name — is skipped. If there is no new file and nothing was posted this week, also
   not ingested, the operator gets one short notice ("Diese Woche keine neue PDF gefunden.", a
   [template](../reference/configuration.md#notices)), at most once per week. Finding nothing
   is not an error: no file in the folder at all gives the same notice.
2. **Render.** `pdftoppm` turns every page into a JPEG (150 dpi by default).
3. **Stamp.** Optionally, a short text is drawn onto the first page or every page, so the pictures
   in the shared album can be told apart. The text is a template; by default it is the post's
   message from step 4 (`KW 51/2026`), which is therefore rendered first. The stamp is off until
   it is [switched on](../reference/configuration.md#stamp).
4. **Message.** The post's text is rendered from a template with values such as the date, the
   ISO week and the file name ([templates](../reference/templates.md)).
5. **Send.** The images go out as Telegram albums of at most ten, with the message as the
   caption of the first image; the original PDF follows as a document (switchable). More than ten
   pages are split into albums of near-equal size, so no album is a lone photo; a one-page PDF is
   a single photo. Every post is checked against Telegram's limits before the first message goes
   out, so a page that is too large stops the run instead of leaving half a post
   ([Telegram calls](../reference/configuration.md#telegram-calls)). See
   [Decisions](decisions.md#telegram-as-the-delivery-channel) for why the limits shape the post.
6. **State.** Every sent message is recorded in the
   [state database](../reference/state-database.md) the moment Telegram confirms it, under the
   post of the file's SHA-256; once the post is complete, the remote file is recorded as seen. So
   a retry, a restart or a catch-up run never sends the same file twice, and a post that failed
   halfway — after the first album, say — continues with the next album instead of starting over,
   without a second caption. A failure on one file stops the run, but the files before it stay
   posted; the failed one is picked up by the next run. `--force` is the only way to send a file
   again ([CLI reference](../reference/cli.md#once)).
7. **Errors.** If a step fails — rclone, pdftoppm, the stamp, the message template, Telegram —
   the failure is logged with its traceback, and the operator gets a short Telegram message
   naming the step and the error ([errors](../reference/configuration.md#errors)); the run is
   tried again later. A missing file is not one of them: that is the "nothing new" notice of
   step 1. Because a failing step fails again on every retry, the same error is sent only once
   per ISO week until a run succeeds; the state database remembers it, so a restart does not
   repeat it either. The error text never contains the bot token or anything else that looks
   like a credential. If Telegram itself is what fails, the error can only be logged.
   [Troubleshoot](../how-to/operate/troubleshoot.md) says what each error means.

`--dry-run` runs steps 1–4 and writes the images, the message and the plan of step 5 to a local
folder instead of sending them ([CLI reference](../reference/cli.md#once)).

## Ingest: the same run, started from the phone

When the operator sends a PDF to the bot with the caption `/ingest`
([why](decisions.md#ingesting-a-pdf-from-the-phone)), the service runs the same steps with a
different start:

```mermaid
flowchart TD
  poll[Poll Telegram for new messages] --> who{From the configured chat?}
  who -- no --> ignore[Ignore, no answer]
  who -- yes --> dl[Download the PDF from Telegram]
  dl --> seen{Already sent?<br>source hash in state}
  seen -- yes --> told[Answer: already sent on …]
  seen -- no --> up[Upload it to the pCloud base folder with rclone,<br>as 2026-KW50_name.pdf]
  up --> steps[Steps 2–6 above: render, stamp,<br>message, send, record]
```

The file is stored in the base folder under a name that starts with the calendar week
(`2026-KW50_<original name>.pdf`, with a counter on a name clash; nothing is overwritten). The post
is recorded under the file's SHA-256, exactly like a weekly one. So when the weekly check later
finds the stored file in the folder, it sees that its hash was already posted and skips it; and
because something was ingested that week, it sends no "no new PDF" notice either. A failure is
reported in the chat as an answer to the `/ingest` message.
