# The weekly run

**Explanation** — background and reasons, not steps.

One run turns every new PDF in the pCloud folder into one Telegram post each. The service
([`kita-service run`](../reference/cli.md#run)) does it once a week on its own, as the **weekly
check** ([when](#when-the-weekly-check-runs)); `kita-service once` does the same run by hand, and
[`/check` in the chat](#check-the-same-run-started-from-the-chat) starts it from the phone. The
steps below link to their reference pages.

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

## Asking for a note first

The steps above are how `kita-service once` posts. The service's folder check — the weekly one
and [`/check`](#check-the-same-run-started-from-the-chat) — puts one step before the post: it
asks the operator for a **note** ([why](decisions.md#asking-for-a-note-before-posting)), a short
text such as `Sommerfest` that the message carries (`KW 51/2026 Sommerfest`).

```mermaid
flowchart TD
  new[A new file, after step 1] --> open{A question about<br>the same content open?}
  open -- yes --> seen[Record it as seen; no second question]
  open -- no --> ask[Render page 1, send it as a question<br>with the button Ohne Notiz]
  ask --> wait{Answer?}
  wait -- "reply with a text" --> post[Remove the button;<br>steps 2–6 with the note]
  wait -- "tap Ohne Notiz" --> post0[Remove the button;<br>steps 2–6 without a note]
  wait -- "none after 6 h" --> remind[One reminder] --> wait
  wait -- "none after 12 h" --> post0
```

- **The check asks, the answer posts.** For each new file, oldest first, the check sends a
  question instead of the post, and records the file as seen. With that it is done: the week's
  check counts as completed once every new file was asked about, and a file asked about is new,
  so there is no "nothing new" notice. The post comes later, when the answer arrives — from the
  bot, which reads the chat anyway.
- **Kept until posted.** The fetched file waits in a folder of its own under `KITA_WORK_DIR`
  (one per SHA-256), so a later file of the same name cannot replace it before its post.
- **Nothing waits forever.** Every tick the loop looks at the open questions in the
  [state database](../reference/state-database.md#pending_notes): one reminder after
  [`bot.note_reminder_after`](../reference/configuration.md#questions-for-a-note), the post
  without a note after `bot.note_timeout`. Like the weekly check itself, that is a question about
  (config, state, now), so a restart in between changes nothing: the reminder is not sent twice,
  and a service that was down past the timeout posts at once.
- **Still exactly once.** A question is sent once per file and content; only the first answer
  counts; the post is recorded like every other one, so a post that fails after the answer is
  retried and resumes instead of starting over.

`/ingest` never asks — its note comes with the command — and neither does `once`, which has
nobody to answer. Turning [`bot.ask_for_note`](../reference/configuration.md#bot) off brings back
the plain run above.

## When the weekly check runs

The service does not sleep until the scheduled moment. It wakes up every tick (a minute by
default) and asks one question: given the config, the state database and the time, is the
weekly check due? This makes a restart, a host that was off, or a failed attempt all the same
case — the next tick simply sees what has not happened yet.

```mermaid
flowchart TD
  tick[Tick] --> slot[The latest slot: schedule.weekday<br>at schedule.time, at or before now]
  slot --> done{Check of the slot's week<br>completed?}
  done -- yes --> wait[Wait for the next slot]
  done -- no --> window{Within the<br>catch-up window?}
  window -- no --> reported{Already reported<br>as missed?}
  reported -- yes --> wait
  reported -- no --> missed[One error message: schedule failed]
  window -- yes --> retry{Failed less than<br>retry_interval ago?}
  retry -- yes --> later[Wait]
  retry -- no --> run[Run the check: steps 1–7 above]
```

- **The slot** is the configured weekday and time in the configured timezone — by default
  Sunday at 18:00, so the posts are ready to forward on Sunday evening. It is a wall-clock time:
  it stays at 18:00 when the clocks change.
- **Catch-up.** A check that has not completed is still run up to `catch_up` (48 hours) after the
  slot. So a host that was off over the weekend still posts on Monday morning, but a PDF is not
  posted days late out of the blue. The window can reach into the next ISO week; the check still
  belongs to the slot's week, and that is the week its record and its "nothing new" notice are
  about.
- **What counts.** Only the weekly check's own record completes the week. A PDF ingested earlier
  in the week does not, and neither does a [`/check`](#check-the-same-run-started-from-the-chat):
  a file someone put into the folder by hand would otherwise wait a whole week. The files they
  posted are not posted twice — the check recognises them.
- **Retries.** A failed check sends its error message (once per week and error), stays
  incomplete and is tried again `retry_interval` (30 minutes) after the attempt, until it
  succeeds or the window ends. Every post that went out before the failure is recorded, so the
  retry continues instead of starting over.
- **Missed.** When the window ends without a completed check, the operator gets one error
  message (step `schedule`), and the service stops trying for that week. Nothing is lost: the
  files that were not posted are still new, and the next week's check posts them, provided they
  are still within `source.max_age_days` — which is why `check-config` warns when that limit is
  shorter than one week plus the catch-up window. A brand-new installation started outside a
  window reports nothing: the service remembers when it first ran, and a window that ended before
  that was not missed, it was never its job.
- **Nothing new.** A check that completes without posting anything sends the "nothing new"
  notice, unless something else (an `/ingest`) was posted in the slot's week.

The exact rules are in [Schedule](../reference/configuration.md#schedule). The service also
reports its own state on a [health endpoint](../reference/health-endpoint.md), so `podman
auto-update` can roll back an image that starts but does not tick. A failed weekly check does
not make it unhealthy: an rclone hiccup is not a reason to roll back.

## Ingest: the same run, started from the phone

When the operator sends a PDF to the bot with the caption `/ingest`
([why](decisions.md#ingesting-a-pdf-from-the-phone)), the service runs the same steps with a
different start:

```mermaid
flowchart TD
  poll[Poll Telegram for new messages] --> who{From the configured chat?}
  who -- no --> ignore[Ignore, no answer]
  who -- yes --> dl[Answer: received;<br>download the PDF from Telegram]
  dl --> seen{Already sent?<br>source hash in state}
  seen -- yes --> told[Answer: already sent on …]
  seen -- no --> up[Upload it to the pCloud base folder with rclone,<br>as 2026-KW50_name.pdf]
  up --> steps[Steps 2–6 above: render, stamp,<br>message, send, record]
```

The file is stored directly in the base folder under a name that starts with the calendar week
of the ingest (`2026-KW50_<original name>.pdf`, from
[`ingest.name`](../reference/configuration.md#ingest), with a counter on a name clash; nothing is
overwritten). The upload and the post are recorded under the file's SHA-256, exactly like a
weekly post. So when the weekly check later finds the stored file in the folder, it sees that its
hash was already posted and skips it; and because something was ingested that week, it sends no
"no new PDF" notice either.

Posts belong to files, not to weeks: an ingest does not complete the week's check. The check
still runs at its slot and posts every other new file it finds, so a PDF that someone put into
the folder by hand in the same week gets its own post.

A failure is reported in the chat as an answer to the `/ingest` message; a failure before the
post — reading the file, choosing its name, the upload — under the step `upload`. Sending the
PDF again retries: a post that stopped halfway resumes, and a file that is already uploaded is
not uploaded a second time. [`kita-service ingest`](../reference/cli.md#ingest) runs the same
steps for a local file.

## Check: the same run, started from the chat

A file that reaches the pCloud folder without the bot — put there by hand, or synced in — would
wait for the next weekly check. When the operator sends `/check` to the bot
([why](decisions.md#checking-the-folder-now)), the service runs the very same check at once:
steps 1–7 above, one post per new file, oldest first, every sent message recorded — after the
[question for a note](#asking-for-a-note-first), like the weekly check. Before it starts, even
before it waits for a running `/ingest`, the bot answers the command with a short
acknowledgement ([`bot.check_started`](../reference/configuration.md#bot)), so the operator
knows the command arrived while a check with several files, or one waiting for the lock, sends
nothing for a while.

It differs from the weekly check only in what it does not do:

- It does **not complete the week's check.** The scheduled check still runs at its slot; the
  files `/check` posted are seen by then and not posted again.
- It **never sends the "nothing new" notice.** If it found nothing new, it answers the `/check`
  message with a short reply ([`bot.check_nothing_new`](../reference/configuration.md#bot),
  default "Keine neuen Dateien.") instead. If it asked about new files, it says how many
  ([`bot.check_asked`](../reference/configuration.md#bot)).
- A failure is reported as an answer to the `/check` message, every time. The posts sent before
  it stay posted; the next `/check` (or the weekly check) continues with the file that failed.

`/check`, the weekly check and `/ingest` share one lock, so they never run at the same time: one
waits for the other.
