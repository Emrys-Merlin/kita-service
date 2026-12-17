# Decisions

**Explanation** — background and reasons, not steps.

kita-service solves a small, recurring chore: once a week a PDF (a newsletter, a menu, a plan)
appears in a cloud folder and has to reach a handful of people — most of them not technical — in
a messenger group, and its pages should end up in a shared photo album. This page records how the
project approaches that and, above all, what it deliberately does **not** do. The original brief
it was built from is kept in the repository as
[`docs/explanation/build-brief.md`](https://github.com/Emrys-Merlin/kita-service/blob/main/docs/explanation/build-brief.md)
(not published on this site: it is a working brief, not documentation).

## One Telegram post, forwarded by hand

kita-service prepares everything and sends it as **one post to the operator's private Telegram
chat**: the page images as an album with a short message, then the original PDF. The operator
forwards that post from the phone — to the messenger group, and the images to the shared album
via the share sheet. That takes about ten seconds a week.

The alternative, posting to the final destinations automatically, does not hold up:

| Destination | Why kita-service does not post there |
|---|---|
| WhatsApp group | The unofficial clients (Baileys, whatsmeow, WAHA and the like) break WhatsApp's terms of service and risk a ban of the number. The official Cloud API's group feature needs an Official Business Account and allows only a few participants. Ten seconds of forwarding is cheaper than either. |
| iCloud shared album | There is no API that adds photos to a shared album. rclone's iCloud Photos support is read-only, and its trust token expires after 30 days. |
| Mac-side automation (folder actions, Shortcuts on a Mac) | Needs an always-on Apple device, which is not assumed. |

So both kinds of automated posting are permanently [out of scope](#out-of-scope), and a proposal
that brings one back has to answer the points above first.

## Telegram as the delivery channel

The Telegram Bot API is a plain HTTPS API with no registration hoops: a bot from @BotFather and
the operator's chat ID are enough. Its messages work with the iOS share sheet, which is what the
manual forwarding needs. kita-service calls the API directly with `httpx` — no bot framework,
because the bot does very little: it sends the post, and it understands two commands,
[`/ingest`](#ingesting-a-pdf-from-the-phone) and [`/check`](#checking-the-folder-now), plus a
help text and [`/version`](#showing-the-running-version).

Telegram limits what "one post" can be:

- A media group (album) holds **at most 10 items**.
- **Photos and documents cannot be mixed** in one media group.
- A caption is at most **1024 characters**.

So a run sends the page images as albums of up to ten, with the message as the caption of the
first image, and then the PDF as a separate document message (switchable, on by default).

A bot may send documents of at most 50 MB, and a scanned PDF can be far larger. Such a PDF is
[left out](../reference/configuration.md#pdf-over-the-limit) by default rather than failing the
post: the post is the point, the page images carry its content, and the PDF is an extra. Failing
would hold back the whole week's post, and every retry would fail the same way. The operator
learns about the missing PDF from a separate notice after the post, not inside it, so the post
that gets forwarded stays clean. The original in the folder is not touched. Shrinking an
oversized PDF so it fits is a possible later step; the old behaviour, failing the post, stays
available as a setting.

## Ingesting a PDF from the phone

The weekly PDF rarely reaches pCloud by itself: usually it arrives on the operator's phone first,
as an e-mail attachment or a chat message. Then the operator sends it to the bot as a document with
the caption `/ingest`. kita-service uploads it to pCloud — into the base folder, where the weekly
check looks, under a name that starts with the calendar week — and sends the usual post back at
once: album, message and PDF, ready to forward. The same works from a shell with
[`kita-service ingest --pdf FILE`](../reference/cli.md#ingest), which is how the upload and the
post are built and tested without any chat.

- **pCloud stays the one archive.** The ingested file lands directly in the base folder, next to
  every other week's file, so nothing exists only in a chat history, and the weekly check sees
  the file too. No subfolder per week: the folder check looks at the base folder only.
- **A name that sorts and never collides.** The name is a template, by default the ISO week at the
  time of the ingest plus the original name (`2026-KW51_Wochenplan.pdf`), so the folder reads in
  order. A name that is taken gets a counter (`_2`, `_3`, …): an ingest never overwrites a file
  and never fails because of a name.
- **Nothing is sent twice.** The post for an ingested file is recorded in the state database like
  a weekly one, under the file's SHA-256. When the weekly check later sees the same file in
  the folder, it finds the post and sends nothing. The upload is recorded as well, so sending
  the PDF again after a failed post resumes the post without a second copy in pCloud.
- **Posts are per file, not per week.** An ingest does not stand in for the week's check: the
  check still runs on its schedule and posts every other new file in the folder — one that
  someone put there by hand, for example. It only skips the ingested one.
- **Only the operator.** A Telegram bot can be found and messaged by anyone. kita-service acts
  only on messages from the configured chat and ignores everyone else without answering.
- **Long polling, not a webhook.** kita-service asks Telegram for new messages (`getUpdates`)
  from inside its loop. A webhook would need a public HTTPS endpoint into the host; polling needs
  no open port.

Telegram lets a bot download files of at most 20 MB, so a larger PDF has to reach pCloud another
way.

## Sending a file again from the chat

Sometimes a file that is already in the folder has to be posted (again): its post failed, the
operator deleted the post, or it should go out now with another note. `/ingest` with the PDF does
not help there: the file may be over the 20 MB a bot can download, it would be uploaded a second
time, and it may not be on the phone at all. `/check` does not either: it sees the file as done.
That left only `once --force` on the server.

So `/ingest` as a **reply to one of the bot's own messages about the file** — the question for a
note, its reminder, or any message of the post — posts that file again from the folder.

- **No new command.** It is `/ingest` with the same `force` and note, pointed at a file by the
  message it answers, just as a reply to a PDF in the chat already was. Replying is how the
  operator already names a file (the answer to a question for a note works the same way).
- **From the folder, not from Telegram.** The bot looks the replied-to message up in the state
  database, which records every message it sent per file, and fetches the file from pCloud by
  the path it was known under. Telegram's download limit does not apply, nothing is uploaded,
  and pCloud stays the one archive. A file replaced in place since is not taken: its SHA-256 no
  longer matches.
- **Still exactly once.** It runs under the same lock as the weekly check and the questions.
  A file whose question is still open is posted with the command's note and the question is
  closed, so the loop does not post it a second time. A file posted before needs `force`, as
  everywhere else.

A late answer to a question whose post failed is the same wish in other words, so it retries the
post at once instead of being turned away as too late; the note of the first answer stays.

## Checking the folder now

Files also reach the pCloud folder without the bot: the operator puts them there by hand (with
the pCloud app on the phone, for example), or something else syncs them in. On its own, such a
file is only picked up by the next weekly check, possibly days later. So the operator can send
`/check` in the same chat they use for `/ingest`, right after dropping the file, and the folder
check runs at once.

`/ingest` does not cover this: the file is already in pCloud — sending it to the bot would upload
a second copy under a name with a counter — and it may not be on the phone as a file at all.

- **No new behaviour, only a trigger.** `/check` runs exactly the weekly check: the same
  selection, the same "new" and "already posted" rules, one post per new file, oldest first,
  under the same lock as the weekly check and `/ingest`. It takes no arguments; to send a file
  again, [reply to the bot's message about it](#sending-a-file-again-from-the-chat) with
  `/ingest force`.
- **It is not the week's check.** The scheduled check still runs at its slot, and the weekly
  "nothing new" notice comes only from it. Files that `/check` posted are seen by then and not
  posted again. An empty `/check` gets a short answer of its own instead.

So the bot stays a small tool, not a general chat bot.

## Showing the running version

The container follows its major tag with automatic updates, so the operator often cannot tell
which release runs: a fix was merged, but has the server picked it up yet? `--version`, the
health endpoint and the image all answer that, but each needs a shell on the host. The operator
is already in the bot's chat, so `/version` answers it from the phone.

It only reads the service's own version: no folder, no state besides the record of the update,
and no lock, so it answers at once even while a check runs. It shows only the version — uptime
and check times are the health endpoint's job. The template variable `version` is allowed only
in its answer, so it never ends up in a post that is forwarded to the group.

## Asking for a note before posting

A post's message can carry a short **note** — `KW 50/2026 Sommerfest` — that tells the group
what this week's PDF is about. With `/ingest` the operator gives it with the command. A file the
folder check finds on its own had no way to get one, and those are exactly the files the operator
did not just handle by hand. So before the service posts a file the folder check found, it asks:
page 1 as a photo, a question, and a button for "no note".

- **A button plus a reply, not a form.** Telegram has no message with both a button and a text
  field. A button alone cannot carry text, and a free text message alone would be ambiguous with
  several open questions. So the "no note" answer is an inline button, and the note is a normal
  reply to the question: the reply names the question it answers, which also tells two files
  apart.
- **Not reactions.** A 👍/👎 on the question would be quicker, but bots receive reactions less
  reliably (they are not delivered in every chat), and a reaction cannot carry a note anyway. A
  labelled button is clearer.
- **Page 1 as the question.** The operator sees which file it is about — and, with the stamp on,
  how its pages will look — without opening anything.
- **Never blocking.** An unanswered question gets one reminder and then posts without a note. A
  busy week still gets its post, just without the note; the times are configurable.
- **A late answer is not turned away while nothing went out.** If the post after the first
  answer failed, a second answer retries it at once, with the first answer's note, rather than
  claiming the file was sent; to post with another note, `/ingest NOTE` as a reply to the
  question does that ([Sending a file again from the chat](#sending-a-file-again-from-the-chat)).
- **Only where someone can answer.** The question needs the bot that reads the chat. `once` on the
  command line and `/ingest` never ask, and `bot.ask_for_note = false` restores posting right
  away.

## pCloud through rclone

The PDFs already arrive in pCloud, and rclone already talks to it. kita-service calls `rclone`
rather than the pCloud API — to list and fetch the folder's files and to upload an ingested one —
so another storage backend is a different rclone remote, not new code. rclone refreshes the pCloud
OAuth token by itself and **writes it back to its config file**; that file therefore lives on the
writable data volume, never on a read-only mount.

Which files a run posts was open at first; a folder per ISO week, the newest file in a folder or
a filename pattern were all plausible. The decided model is simpler: **every new file in the base
folder gets its own post**, oldest first.

- **Ingest is the main path.** Most weeks the PDF reaches the operator's phone first, so it is
  sent to the bot with `/ingest`. kita-service stores it in the base folder under a name that
  starts with the calendar week — `2026-KW50_<original name>.pdf`, with `_2` and so on on a name
  clash, never overwriting — and posts it at once.
- **Files dropped in by hand are not missed.** A weekly folder check posts every file that is
  new since the last one, not just the newest, so two PDFs in one week give two posts — each
  after [a question for a note](#asking-for-a-note-before-posting). A file
  that was already posted — an ingested one, for example — is recognised by its SHA-256 and
  skipped.
- **An old archive is not flooded out.** Only files modified within the last
  [`source.max_age_days`](../reference/configuration.md#file-selection) count, so pointing a first
  deployment at a folder with years of PDFs does not post all of them.
- **A quiet week is visible.** If a week brings no new file and nothing was ingested, the bot
  sends one short notice instead of staying silent, so the operator knows the check ran.

"New" means not seen by an earlier check: kita-service remembers every listing entry it dealt
with (path, size and modification time), so a seen file is not even fetched again, while a file
replaced in place counts as new. What is never posted twice, though, is the content: a post
belongs to the file's SHA-256, not to a week or a name. That is what lets an ingested file, or
the same PDF uploaded twice under different names, be recognised and skipped. The SHA-256 is
computed from the fetched bytes, not taken from the remote, so it does not depend on which
hashes a storage backend supports.

## A long-running service with a reconcile loop

kita-service runs the same way as its sibling project odin: one rootless podman container,
started by a systemd Quadlet unit, that stays up and checks on every tick what is due, given the
config, the state database and the current time. It never "sleeps until Monday". The reasons:

- **Catch-up.** If the host was off at the scheduled time, the next tick sees that the week's
  folder check has not completed and runs it — within a configurable catch-up window, so files
  are not posted days late out of the blue. A window that ends without a completed check is
  reported once; the files wait for the next week's check.
- **Exactly once.** Every sent message is recorded in the state database, together with the
  source file's identity. A retry, a restart or a catch-up never sends the same thing twice; a
  run that failed halfway continues where it stopped.
- **Safe updates.** The container has a health endpoint and the unit uses `Notify=healthy`, so
  `podman auto-update` can roll back an image that starts but cannot work. A one-shot timer job
  would only fail at its next run, a week later.

A systemd `.timer` with `Persistent=true` was the first idea and would also catch up missed runs,
but it gives none of the health-checked rollback and needs its own idempotency anyway.

## Templates are Jinja2

The message text, the stamp and the file names are templates in the config, so they can change
without a release. They are [Jinja2](https://jinja.palletsprojects.com/) templates: the syntax is
widely known, and conditions (`{% if pages > 10 %}`) and filters come for free. Two rules keep a
typo from surfacing only on the next Monday: every template is checked when the config loads, and
a variable a template cannot use is an error then, not an empty string later. The
[templates reference](../reference/templates.md) lists the variables.

## Configuration and secrets

What kita-service does — schedule, timezone, message template, stamp, whether to send the PDF,
which files count — lives in a TOML config file. Where it does it and with which
credentials — bot token, chat ID, rclone remote and path — comes from environment variables in an
`EnvironmentFile`. Nothing secret is in the repository.

Several details were open when the project started and are configurable instead of guessed: the
stamp's text and placement, the day and time of the weekly run, and the message text. The
file-selection rule was open too; it is now [decided](#pcloud-through-rclone), with the name
pattern and the age limit left configurable.

## Out of scope

- Any automated posting to WhatsApp (no WAHA, Baileys, whatsmeow or Cloud API).
- Any upload to iCloud (Drive or Photos).
- A general chat bot. The bot knows `/ingest`, `/check`, `/version`, a help text and the answers to its own
  question for a note; it does not answer anyone but the configured chat.
