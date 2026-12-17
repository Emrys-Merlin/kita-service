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
| `stamp.enabled` | `false` | `true` or `false` | Draw the [stamp](#stamp) onto the page images. |
| `stamp.text` | `"{{ caption }}"` | a [template](templates.md) | The stamp's text; the default is the post's message. |
| `stamp.pages` | `"first"` | `"first"` or `"all"` | Which pages get the stamp. |
| `stamp.position` | `"top-right"` | `top-left`, `top-center`, `top-right`, `bottom-left`, `bottom-center`, `bottom-right` | Where on the page. |
| `stamp.font_size` | `0.025` | 0.005–0.5 | Height of the text as a fraction of the page height. |
| `stamp.margin` | `0.015` | 0–0.25 | Distance of the box from the page edges, as a fraction of the page height. |
| `stamp.color` | `"#000000"` | `#rrggbb` or `#rrggbbaa` | Colour of the text. |
| `stamp.background` | `"#ffffffcc"` | `#rrggbb` or `#rrggbbaa` | Colour of the box behind the text; `cc` is 80 % opaque. |
| `stamp.font` | *(none)* | path of a TrueType/OpenType file | The font; without it, the font bundled with Pillow. |
| `telegram.send_pdf` | `true` | `true` or `false` | Send the original PDF as a document after the page images. |
| `telegram.pdf_too_large` | `"skip"` | `"skip"` or `"fail"` | What a post does with a PDF over Telegram's 50 MB limit for documents, see [PDF over the limit](#pdf-over-the-limit). |
| `ingest.name` | `"{{ iso_year }}-KW{{ iso_week }}_{{ original_name }}{{ ext }}"` | a [template](templates.md) that gives a plain file name | The name an ingested PDF is uploaded under in the base folder, see [Ingest](#ingest). |
| `errors.template` | `"⚠️ kita-service: {{ step }} failed — {{ error }}"` | a [template](templates.md), at most 4096 characters rendered | The message sent to the chat when a step fails, see [Errors](#errors). Empty: no error messages. |
| `notices.nothing_new` | `"Diese Woche keine neue PDF gefunden."` | a [template](templates.md), at most 4096 characters rendered | The notice for a week without a new PDF, see [Notices](#notices). Empty: no notice. |
| `notices.pdf_too_large` | `"{{ file_name }} ist {{ size }} groß – Telegram erlaubt höchstens {{ limit }}. Der Beitrag wurde ohne PDF gesendet."` | a [template](templates.md), at most 4096 characters rendered | The notice after a post sent without its PDF, see [PDF over the limit](#pdf-over-the-limit). Empty: no notice. |
| `schedule.weekday` | `"sunday"` | `"monday"` … `"sunday"` (any case) | The day of the weekly check, see [Schedule](#schedule). |
| `schedule.time` | `"18:00"` | `"00:00"`–`"23:59"` | The time of the weekly check, in `timezone`. |
| `schedule.catch_up` | `"48h"` | a [duration](#durations), more than 0 and less than 7 days | How long after the scheduled time a check that has not completed is still run. |
| `schedule.retry_interval` | `"30m"` | a [duration](#durations), more than 0 | How long after a failed attempt the check is tried again. |
| `schedule.tick` | `"60s"` | a [duration](#durations), 1s–1h | How often the service looks at what is due. |
| `bot.enabled` | `true` | `true` or `false` | Read the chat for [commands](cli.md#bot-commands) while `run` runs, see [Bot](#bot). |
| `bot.poll_timeout` | `"50s"` | a [duration](#durations), 1s–5m | How long one request for new messages waits (long polling). |
| `bot.help` | *(German usage text, see the example file)* | a [template](templates.md), at most 4096 characters rendered | The answer to `/help` and `/start`. |
| `bot.received` | `"PDF erhalten, wird hochgeladen …"` | the same | The first answer to `/ingest` with a PDF. |
| `bot.already_sent` | `"Diese PDF wurde schon am {{ date }} gesendet. Mit /ingest force schicke ich sie noch einmal."` | the same | The answer when the PDF was posted before. |
| `bot.not_a_pdf` | `"Bitte schick eine PDF als Datei mit der Bildunterschrift /ingest, oder antworte mit /ingest auf eine PDF im Chat."` | the same | The answer to `/ingest` without a PDF. |
| `bot.too_large` | `"Die Datei ist größer als 20 MB. So große Dateien kann ein Bot nicht herunterladen: Bitte lege sie auf anderem Weg in den Ordner."` | the same | The answer to `/ingest` with a file over 20 MB. |
| `bot.check_started` | `"Suche nach neuen Dateien …"` | the same | The first answer to `/check`, sent at once, before the check runs. |
| `bot.check_nothing_new` | `"Keine neuen Dateien."` | the same | The answer to `/check` when it posted nothing and asked about nothing. |
| `bot.check_asked` | *(German text with `count`, see the example file)* | the same, with `count` | The answer to `/check` when it asked for a note about new files. |
| `bot.version` | `"kita-service {{ version }}"` | the same, with `version` | The answer to `/version`. |
| `bot.ask_for_note` | `true` | `true` or `false` | Ask for a note before the folder check posts a new file, see [Questions for a note](#questions-for-a-note). `false`: post right away. |
| `bot.note_reminder_after` | `"6h"` | a [duration](#durations), more than 0 | When, counted from the question, one reminder is sent if it has no answer. |
| `bot.note_timeout` | `"12h"` | a [duration](#durations), longer than `bot.note_reminder_after` | When, counted from the question, the file is posted without a note if it has no answer. |
| `bot.note_question` | `"Neue Datei: {{ file_name }} ({{ pages }} Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe auf „Ohne Notiz“."` | a [template](templates.md) with `file_name` and `pages`, not empty, at most 1024 characters rendered | The question's caption. |
| `bot.no_note_button` | `"Ohne Notiz"` | a [template](templates.md), not empty | The text of the question's button. |
| `bot.no_note_toast` | `"Wird ohne Notiz gesendet."` | a [template](templates.md), at most 200 characters rendered | The short notice Telegram shows when the button is tapped. Empty: none. |
| `bot.note_reminder` | `"Noch keine Antwort – ohne Notiz wird die Datei in {{ remaining }} gesendet."` | a [template](templates.md) with `file_name`, `pages` and `remaining`, at most 4096 characters rendered | The reminder. Empty: no reminder. |
| `bot.note_too_late` | `"Diese Datei wurde schon gesendet."` | a [template](templates.md), at most 4096 characters rendered | The answer to an answer for a question whose file was already posted. |
| `bot.note_retry` | `"Der Beitrag ist noch nicht raus – ich versuche es jetzt noch einmal."` | the same | The answer to an answer for a question that was answered before but whose post is not out yet (it failed); the post is tried again at once. |
| `bot.resend_received` | `"Wird erneut gesendet …"` | the same | The first answer to [`/ingest` as a reply](cli.md#ingest-reply) to the bot's message about a file, before the file is posted again. |
| `bot.file_gone` | `"Die Datei ist nicht mehr im Ordner."` | the same | The answer to [`/ingest` as a reply](cli.md#ingest-reply) to the bot's message about a file that is no longer in the base folder. |

`render.dpi` stops at 300 because Telegram rejects photos whose width plus height exceeds
10000 px, and it recompresses larger photos anyway, so a higher value only costs time.

### File selection

A run lists the files directly in the remote folder (`KITA_RCLONE_PATH` on `KITA_RCLONE_REMOTE`,
see [below](#environment-variables)); subfolders are not searched. A file is a candidate if its
name matches `source.pattern` (a shell-style glob: `*`, `?`, `[…]`) and it was modified at most
`source.max_age_days` days before now, measured from the current time, not from a calendar
week. Candidates are handled oldest first by modification time; files with the same time are
ordered by name. Having no candidate is not an error: the check simply finds nothing new.

The age limit keeps a first run over a folder with years of PDFs from posting all of them. Keep it
well above one week: a file uploaded just after one weekly check is already about seven days old
at the next one, more if that check runs late. A generous limit costs nothing, because a file that
was already posted is never posted again.

Which candidates are new is decided by the [state database](state-database.md): a candidate seen
by an earlier check (same path, size and modification time) is not fetched again, and one whose
content (SHA-256) was already posted is not posted again ([`once`](cli.md#the-folder-check)).
Files outside the selection are never recorded, so raising the age limit later makes older files
candidates again.

### Message

`message.template` is the text of the post: the caption of the first page image, sent as plain
text. It is a [Jinja2 template](templates.md) with all the
[shared variables](templates.md#variables), checked when the config loads; the rendered text may
have at most 1024 characters ([length limit](templates.md#length-limit)). It may be a multi-line
TOML string (`"""…"""`). An empty text means a post without a caption.

The default gives `KW 51/2026`, or `KW 51/2026 Sommerfest` when the note is `Sommerfest`.

### Stamp

The stamp is a short text drawn onto the page images before they are sent, so the pictures in a
shared album can be told apart. It is off by default (`stamp.enabled = false`); while it is off
the page files are not changed at all.

- **Text.** `stamp.text` is a [Jinja2 template](templates.md) with the
  [shared variables](templates.md#variables) plus two of its own: `caption`, the post's
  [message](#message) as rendered for this file, and `page`, the number of the page being stamped.
  The default `{{ caption }}` stamps the message (`KW 51/2026`, or `KW 51/2026 Sommerfest` with
  a note); `{{ date }} · {{ page }}/{{ pages }}` would number the pages instead. A multi-line text
  is stamped line by line. A page whose text is empty is left as it is. Like the message, the
  template is checked when the config loads, also while the stamp is off.
- **Pages and place.** `stamp.pages` is `"first"` or `"all"`; `stamp.position` is one of the six
  places on the top or bottom edge. Several lines are aligned to the same side.
- **Size.** `stamp.font_size` and `stamp.margin` are fractions of the page height, so the stamp
  looks the same at any [`render.dpi`](#config-file): at the defaults, on an A4 page at 150 dpi
  (1754 px high), the text is 44 px high and its box sits 26 px from the edges.
- **Too long.** Text wider than the page less both margins shrinks until it fits, down to 6 px;
  a text that is still too wide then is cut off at the right edge of the page. Nothing fails.
- **Look.** The text is drawn in `stamp.color` on a box in `stamp.background` that reaches a
  little beyond it, so the stamp stays legible on any page. Both colours take an optional
  opacity: `#ffffffcc` is white at 80 %, `#ffffff00` is no box at all. Hex colours only, no
  colour names.
- **Font.** Without `stamp.font`, the stamp uses the font bundled with Pillow, so the container
  needs no font package. `stamp.font` takes the path of a TrueType or OpenType file instead (it
  must be readable inside the container, for example on a mounted volume); a file that cannot be
  loaded is a configuration error.

Stamped pages are saved again as JPEG with [`render.jpeg_quality`](#config-file); no other image
processing happens.

### Errors

When a step of a run fails, kita-service logs the failure with its traceback and sends one short
text message to `TELEGRAM_CHAT_ID`, rendered from `errors.template`. It is a
[Jinja2 template](templates.md) with the [time variables](templates.md#variables) and two of its
own: `step`, the step that failed, and `error`, what went wrong. The default gives

```text
⚠️ kita-service: fetch failed — list: rclone failed with exit code 3: directory not found
```

- **Steps.** `upload`, `fetch`, `render`, `stamp`, `message`, `send` and `schedule` (a [missed
  weekly check](#schedule)); what each covers and what to do
  about it is in [Troubleshoot](../how-to/operate/troubleshoot.md).
- **The error text.** The error's message on one line (line breaks and runs of spaces become one
  space), without log timestamps, cut to 300 characters with `…`. The bot token never appears;
  neither does anything that looks like a credential: other bot tokens, `user:password@` in a
  URL, `Bearer …`, values of keys such as `token`, `access_token`, `password` or `secret`, and
  long runs of mixed letters and digits (except lowercase hex, such as a file's sha256) are
  replaced by `***`. The [log](cli.md#logging) is redacted the same way.
- **At most once.** An error message is sent at most once per ISO week for the same `step` and
  the same error text, until a run succeeds; a different error, or the same one in the next ISO
  week, is sent at once. The sent messages are recorded in the
  [state database](state-database.md#error_notifications).
- **Telegram is the problem.** If the error message itself cannot be sent, that is only logged.
- **Text.** The rendered text may have at most 4096 characters (a Telegram message); a longer
  one is cut. A template that fails on the real values is logged, and the error goes out in the
  fixed text `kita-service: STEP failed — ERROR` instead. An empty template turns error messages
  off; failures are still logged and still set the exit code.

### Notices

`notices.nothing_new` is the text sent when the scheduled weekly check
([`run`](cli.md#run), see [Schedule](#schedule)) finds no new PDF. It is not
an error and does not use `errors.template`. It is sent at most once per ISO week, and only if
nothing at all was posted in that week, also not with `/ingest`. `once` never sends it, it only
prints `nothing new`. The template has the [time variables](templates.md#variables). An empty
template turns the notice off. When it is sent is described in
[The weekly run](../explanation/weekly-run.md).

`notices.pdf_too_large` is the text sent after a post whose PDF was left out because it is over
Telegram's limit for documents, see [PDF over the limit](#pdf-over-the-limit). Its template has
the [time variables](templates.md#variables), `file_name`, `size` and `limit`. An empty template
turns the notice off; the left-out PDF is still logged as a warning.

### PDF over the limit

A bot may send documents of at most 50 MB (50,000,000 bytes, see
[Telegram calls](#telegram-calls)). With [`telegram.send_pdf`](#config-file) on, a PDF over that
limit is handled by `telegram.pdf_too_large`:

| Value | What happens |
|---|---|
| `"skip"` (default) | The post is sent without the PDF: the page images and the message as usual. Then [`notices.pdf_too_large`](#notices) follows as a separate message, so the post the operator forwards stays clean. |
| `"fail"` | Nothing of the post is sent; the send fails with `cannot send the post: NAME.pdf is … MB, documents may have at most 50.0 MB`, is reported like any [error](#errors) and tried again later. |

It applies to every post, whatever started it: the weekly check, `/check`, `once` and `/ingest`.
The PDF in the remote folder is not changed. The notice is a step of the post, recorded in the
[state database](state-database.md#messages) like the page images, so a resumed post never sends
it twice; only `--force` sends the post again. In a dry run, [`plan.txt`](cli.md#once) shows the
skipped PDF and the notice's text. A post that failed with `"fail"` (or before this setting
existed) goes out without the PDF at its next attempt once the setting is `"skip"`.

Only Telegram's limit counts: there is no separate size threshold, and the PDF is not shrunk.

### Ingest

A PDF the operator sends in — with [`kita-service ingest`](cli.md#ingest), or
[`/ingest`](cli.md#ingest-command) in the chat — is uploaded **directly into
the base folder** (`KITA_RCLONE_PATH` on `KITA_RCLONE_REMOTE`, no subfolder) and posted at once.

- **Name.** `ingest.name` is a [Jinja2 template](templates.md) with the
  [time variables](templates.md#variables), computed for the moment of the ingest in
  [`timezone`](#config-file), and two of its own: `original_name`, the PDF's file name without
  its extension, and `ext`, its extension in lower case (`.pdf`). The default gives
  `2026-KW51_Wochenplan.pdf` for `Wochenplan.pdf` ingested in ISO week 51 of 2026. The rendered
  name must be a plain file name: not empty, no `/`, not `.` or `..`; otherwise it is a
  configuration error when the config loads (checked with the
  [example values](templates.md#variables)), or an `upload` error at run time.
- **Name clash.** If a file or folder of that name already exists in the base folder (ignoring
  upper/lower case), a counter is added before the extension: `2026-KW51_Wochenplan_2.pdf`, then
  `_3`, and so on, until the name is free. An existing file is never overwritten, and a clash
  never fails the ingest. The upload itself uses `rclone copyto --immutable`, so even a file that
  appears between the check and the upload is not replaced.
- **The folder check.** Keep the name matching [`source.pattern`](#file-selection):
  the next folder check then lists the uploaded file, finds its SHA-256 already posted and records
  it as seen without posting it again. [`check-config`](cli.md#check-config) shows the name for
  an example file and warns if it does not match.
- **Retries.** Every upload is recorded in the [state database](state-database.md#uploads). If
  the post of an ingested PDF fails after the upload, ingesting the same PDF again resumes the
  post without uploading it a second time. With `--force` it is uploaded again, under the next
  free name.

### Schedule

[`kita-service run`](cli.md#run) does the weekly folder check (the same check as
[`once`](cli.md#the-folder-check)) on its own:

- **The slot.** Every ISO week has one slot: `schedule.weekday` at `schedule.time`, on the wall
  clock of [`timezone`](#config-file). It stays at that wall-clock time across the daylight
  saving switches. A time that does not exist on the day (skipped by the spring switch, for
  example `02:30`) falls one hour later; one that exists twice (autumn) is the first one.
- **Due.** The check of a week is due from its slot until `schedule.catch_up` after it, until it
  has completed. If the service was not running at the slot, it runs the check as soon as it is
  up again within that window. The window may reach into the next ISO week (the default: Sunday
  18:00 until Tuesday 18:00); the check still belongs to the slot's week. Only the scheduled
  check counts: a post made with `/ingest` or `once` that week does not complete it.
- **Retry.** A check that fails sends an [error message](#errors), stays incomplete and is tried
  again `schedule.retry_interval` after the failed attempt, as long as the window lasts. Files
  posted before the failure are not sent again.
- **Missed.** When the window ends without a completed check, one error message with the step
  `schedule` is sent (for example `⚠️ kita-service: schedule failed — the weekly check for
  2026-W50 did not complete before its catch-up window ended (2026-12-15 18:00 CET); …`), and
  nothing more is done for that week. Files not posted stay new and are posted by the next
  week's check, as long as they are still within `source.max_age_days`. Only windows that ended
  after the service first ran are reported (the first start is recorded in the
  [state database](state-database.md#service_state)): a new installation started outside a
  window sends nothing about the week before it and waits for the next slot.
- **Nothing new.** A completed check that posted nothing sends the ["nothing new"
  notice](#notices), if nothing else was posted in the slot's week.
- **Tick.** Every `schedule.tick` the service looks at the
  [state database](state-database.md#weekly_checks) and the time and does what is due. A shorter
  tick reacts faster after a start; nothing else depends on it.

[`check-config`](cli.md#check-config) prints the next slot, and warns if
`source.max_age_days` (when not 0) is shorter than one week plus `schedule.catch_up`: a file
uploaded right after one check could then be too old for the next one.

### Bot

While [`kita-service run`](cli.md#run) runs, the bot reads the chat for
[commands](cli.md#bot-commands): `/ingest` with a PDF, `/check`, `/version`, `/help`. `bot.enabled = false` turns it
off entirely: `run` then asks Telegram for nothing and only does the weekly check.

- **Polling.** The bot asks Telegram for new messages with long polling (`getUpdates`): each
  request waits up to `bot.poll_timeout` for a message and returns at once when one arrives, so
  answers come within a second or two; no port is opened. A failed request is logged and
  retried after 5 s, then 10 s, 20 s, … up to 5 minutes (longer if Telegram asks for it with
  `429`); a successful one starts over at 5 s. Polling that fails for longer than 3 ×
  `bot.poll_timeout` (at least one minute) makes the [health endpoint](health-endpoint.md#down)
  report the service down; a failed `/ingest` or `/check` does not.
- **Answers.** `bot.help`, `bot.received`, `bot.already_sent`, `bot.not_a_pdf`,
  `bot.too_large`, `bot.resend_received`, `bot.file_gone`, `bot.check_started`, `bot.check_nothing_new`,
  `bot.check_asked` and `bot.version` are the bot's answers,
  [Jinja2 templates](templates.md) with the [time variables](templates.md#variables) (`bot.check_asked`
  also gets `count`, `bot.version` also `version`), checked when the config loads. In
  `bot.already_sent` the time variables are those of the moment the earlier post completed, so
  `{{ date }}` is the day it was sent; in the others they are the current time. An empty text
  sends no answer. Error messages use [`errors.template`](#errors) instead.
- **German by default.** The defaults are German, like the operator's chat; change them freely.
  The default `bot.help` is

    ```text
    Schick mir eine PDF als Datei mit der Bildunterschrift /ingest. Ich lege sie im Ordner ab und schicke dir den Beitrag zum Weiterleiten zurück.

    /ingest Sommerfest – hängt den Text an die Nachricht an.
    /ingest force – schickt eine PDF noch einmal, die schon gesendet wurde.
    Du kannst auch mit /ingest auf eine PDF im Chat antworten.
    Antworte mit /ingest force auf meine Frage oder einen Beitrag zu einer Datei im Ordner, um sie noch einmal zu schicken – auch PDFs über 20 MB.

    /check – prüft den Ordner jetzt auf neue PDFs (zum Beispiel eine PDF, die du selbst in den Ordner gelegt hast).

    Zu jeder neuen PDF im Ordner – bei /check und bei der wöchentlichen Prüfung – frage ich dich zuerst nach einer Notiz: Antworte auf die Frage mit dem Text, oder tippe auf „Ohne Notiz“. Danach schicke ich dir den Beitrag.

    /version – zeigt die laufende Version.
    ```

    It describes the default behaviour, [questions for a note](#questions-for-a-note) included;
    it does not change with the settings, so adapt it when you turn `bot.ask_for_note` off.

- **Command menu.** The descriptions in the chat's command menu (`/ingest`: "PDF hochladen und
  als Beitrag zurückschicken", `/check`: "Ordner jetzt nach neuen PDFs durchsuchen", `/help`:
  "Kurze Anleitung", `/version`: "Laufende Version anzeigen") are fixed.

### Questions for a note

A post's message can carry a short **note** ([`note`](templates.md#variables); the default
[`message.template`](#message) appends it: `KW 51/2026 Sommerfest`). `/ingest` takes it with the
command. For the files the **folder check** finds — the weekly check and
[`/check`](cli.md#check-command) — the bot asks for it, while `bot.ask_for_note` is `true` (the
default) and the bot runs ([`bot.enabled`](#bot)). Without the bot nobody could answer, so
`bot.enabled = false` posts right away; so do [`once`](cli.md#once) and `/ingest`, always.

1. **The question.** For each new file, oldest first, instead of the post: page 1 as a photo
   (stamped if the [stamp](#stamp) is on) with the caption `bot.note_question` and one button,
   `bot.no_note_button`. The file is kept in `KITA_WORK_DIR/notes/SHA256/` until it is posted,
   recorded in [`pending_notes`](state-database.md#pending_notes), and recorded as seen
   (`asked`). A file whose content already has an open question (the same PDF under a second
   name) gets no second one. The weekly check is complete once every new file is asked about;
   a file asked about counts as new, so no ["nothing new" notice](#notices) goes out.
2. **The answer.** A text reply to the question (Telegram's *Reply*) is the note, trimmed. A tap
   on the button means no note; Telegram shows `bot.no_note_toast`. Either way the button is
   removed and the file is posted at once, with the note in its message. Only the first answer
   counts: a later one, or one after the timeout, gets `bot.note_too_late` as a reply and posts
   nothing — unless the post is not out yet (it failed and waits for its retry): then the later
   answer gets `bot.note_retry` and the post is tried again at once, with the first answer's
   note; the later answer's text is ignored. Answers from other chats are ignored, like every
   message from them. To post with another note, or to post before the question is answered,
   reply to the question with [`/ingest NOTE`](cli.md#ingest-reply).
3. **No answer.** `bot.note_reminder_after` after the question, one reminder goes out as a reply
   to it (`bot.note_reminder`; `remaining` is the time left, in German, rounded to a quarter of
   an hour: `6 Stunden`). `bot.note_timeout` after the question, the file is posted without a
   note and the button is removed. Both are checked on every [tick](#schedule) against the
   state database, so they also happen after a restart; a service that was down past the timeout
   posts at once, without the reminder.
4. **Failures.** A question, reminder or post that fails sends an [error message](#errors) —
   as a reply to the question (or to `/check`), the first time — and is tried again
   [`schedule.retry_interval`](#schedule) later, until it succeeds, or at once on a later answer
   to the question (its error message goes out once a week, like the loop's). A question is never sent
   twice for the same file, and a post that stopped halfway resumes.

The questions, the answers and the posts all run under the same lock as the weekly check,
`/check` and `/ingest`, one at a time. If the same PDF was posted another way while its question
waited (by `/ingest`, say), the answer sends nothing and gets `bot.note_too_late`.

### Durations

`schedule.catch_up`, `schedule.retry_interval`, `schedule.tick`, `bot.poll_timeout`,
`bot.note_reminder_after` and `bot.note_timeout` are durations: whole numbers, each followed by a unit — `d` (days), `h` (hours), `m` (minutes), `s` (seconds) — written
together without spaces: `"48h"`, `"30m"`, `"60s"`, `"1d12h"`, `"1h30m"`.

Each later issue adds its own keys here.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `KITA_LOG_LEVEL` | `INFO` | Log level: `DEBUG`, `INFO`, `WARNING` or `ERROR` (case-insensitive). Logs go to stdout. Any other value is a configuration error (exit code 2). |
| `KITA_RCLONE_REMOTE` | *(none)* | The rclone remote with the PDFs, as rclone writes it, for example `pcloud:`. Required to fetch from the remote; missing, it is a configuration error (exit code 2) unless `once --pdf` is given. The prefix is `KITA_` because rclone reads `RCLONE_*` variables as its own flags. |
| `KITA_RCLONE_PATH` | empty | The base folder on the remote, for example `Kita/Plan`. Empty means the remote's root. Leading and trailing `/` are ignored. |
| `KITA_DB` | `kita-service.db` in the working directory | Path of the [state database](state-database.md), an SQLite file. Created (with its tables) if missing; its folder must exist. `once --dry-run` only reads it. The container image sets it ([below](#environment-variables-set-by-the-container-image)). |
| `KITA_WORK_DIR` | `kita-service/work` in the system temp folder | Where fetched PDFs are copied, and where `once` without `--dry-run` renders the pages (`KITA_WORK_DIR/pages/`). The container image sets it ([below](#environment-variables-set-by-the-container-image)). |
| `KITA_HEALTH_PORT` | `8081` | The port of the [health endpoint](health-endpoint.md) of `run`, on all interfaces, and the port [`health`](cli.md#health) asks. `0` turns the endpoint off. Anything but a number 0–65535 is a configuration error (exit code 2). |
| `TELEGRAM_BOT_TOKEN` | *(none)* | The bot's token from @BotFather (`123456:ABC…`). Required to send, and for `run`; `once --dry-run` and `check-config` work without it. Missing or malformed, it is a configuration error (exit code 2). It is never printed or logged. |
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
| PDF (with `send_pdf`) | at most 50 MB (50,000,000 bytes); with [`telegram.pdf_too_large`](#pdf-over-the-limit) `"skip"` (the default) a larger PDF is left out instead |

Pages are not resized to fit; lower [`render.dpi`](#config-file) instead. An error from Telegram
(for example `429 Too Many Requests`, with its `retry after N s`) fails the run with exit code 1;
messages sent before it stay sent.

The [bot](#bot) reads with these calls:

| Call | When |
|---|---|
| `setMyCommands` | Once at the start of `run`: the command menu. |
| `getUpdates` | Continuously, with `timeout` = [`bot.poll_timeout`](#bot), `allowed_updates` = `["message", "callback_query"]` (`["message"]` while [`bot.ask_for_note`](#questions-for-a-note) is `false`) and `offset` = the update after the last handled one. The request may take 10 s longer than the timeout before it counts as failed. |
| `getFile`, then a download from `api.telegram.org/file/bot…/PATH` | For each `/ingest` with a PDF of at most 20 MB. |
| `sendMessage` | For each answer, as a reply to the command (or to the note, or the question). |
| `answerCallbackQuery` | For each tap on a button, with [`bot.no_note_toast`](#bot) as its notice when the tap counts. |

For the [questions for a note](#questions-for-a-note) the service sends with its own connection:

| Call | When |
|---|---|
| `sendPhoto` with `reply_markup` | The question: page 1, the caption, an inline keyboard with one button whose `callback_data` is `nonote:ID` (the row in [`pending_notes`](state-database.md#pending_notes)). |
| `sendMessage` | The reminder, as a reply to the question. |
| `editMessageReplyMarkup` | After the answer or the timeout: removes the button from the question. A failure is only logged. |

The bot uses a connection of its own, so a long poll never waits for a post being sent, or the
other way round. The bot token is part of every URL and appears in no log line or error message.
