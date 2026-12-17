# Templates

**Reference** — exact facts to look up.

Texts that kita-service writes are templates in the [config file](configuration.md#config-file),
so they can change without a release:

| Key | Text | Variables |
|---|---|---|
| [`message.template`](configuration.md#message) | The post's text: the caption of the first page image. | the [shared variables](#variables): time and file |
| [`stamp.text`](configuration.md#stamp) | The text drawn onto the page images. | the shared variables, `page` and `caption` |
| [`errors.template`](configuration.md#errors) | The message sent to the chat when a step fails. | the [time variables](#variables), `step` and `error` |
| [`notices.nothing_new`](configuration.md#notices) | The notice for a week without a new PDF. | the [time variables](#variables) |
| [`notices.pdf_too_large`](configuration.md#pdf-over-the-limit) | The notice after a post sent without its PDF (over Telegram's limit). | the [time variables](#variables), `file_name`, `size` and `limit` |
| [`ingest.name`](configuration.md#ingest) | The file name an ingested PDF is uploaded under. | the [time variables](#variables), `original_name` and `ext` |
| [`bot.help`, `bot.received`, `bot.already_sent`, `bot.not_a_pdf`, `bot.too_large`, `bot.resend_received`, `bot.file_gone`, `bot.check_started`, `bot.check_nothing_new`](configuration.md#bot) | The bot's answers to [commands](cli.md#bot-commands). | the [time variables](#variables); in `bot.already_sent` those of the earlier post |
| [`bot.check_asked`](configuration.md#bot) | The answer to a `/check` that asked for notes. | the [time variables](#variables) and `count` |
| [`bot.version`](configuration.md#bot) | The answer to `/version`. | the [time variables](#variables) and `version` |
| [`bot.note_question`](configuration.md#questions-for-a-note) | The caption of the question for a note. | the [time variables](#variables), `file_name` and `pages` |
| [`bot.note_reminder`](configuration.md#questions-for-a-note) | The reminder to an unanswered question. | the [time variables](#variables), `file_name`, `pages` and `remaining` |
| [`bot.no_note_button`, `bot.no_note_toast`, `bot.note_too_late`, `bot.note_retry`](configuration.md#questions-for-a-note) | The question's button, the notice after a tap, the answers to a late answer. | the [time variables](#variables) |

Each template allows its own set of variables, drawn from the one table [below](#variables); a
variable outside a template's set is a configuration error.

## Syntax

Templates are [Jinja2](https://jinja.palletsprojects.com/en/stable/templates/) templates:

- `{{ date }}` inserts a variable.
- `{% if pages > 10 %}…{% endif %}` is a condition; `{% for %}` loops work too.
- `{{ file_name | upper }}` applies a [filter](https://jinja.palletsprojects.com/en/stable/templates/#builtin-filters).
- `{{ now.strftime('%A') }}` formats the current time any way Python's
  [`strftime`](https://docs.python.org/3/library/datetime.html#format-codes) can (names of days
  and months are English).

The result is plain text: no HTML escaping, no Markdown. Leading and trailing whitespace of the
result is removed. A line that holds only a `{% … %}` tag leaves no empty line behind (Jinja2's
`trim_blocks` and `lstrip_blocks` are on). A multi-line text is a multi-line TOML string:

```toml
[message]
template = """
Wochenplan KW {{ iso_week }}
{% if note %}
{{ note }}
{% endif %}
{{ pages }} Seiten, Stand {{ date }}
"""
```

Templates run in Jinja2's sandbox: reaching into Python internals (`{{ now.__class__ }}`) is an
error.

## Checks when the config loads

Every template is checked when the config is loaded, so `check-config` and every command fail with
a configuration error (exit code 2) that names the key, for example `message.template`, if

- the template has a syntax error (`{{ date `; the message names the line),
- it uses a variable that this template does not allow (a typo such as `{{ datum }}`), or
- rendering it with the [example values](#variables) fails, or gives a text longer than the
  template allows: 1024 characters for `message.template` and `bot.note_question`, 200 for
  `bot.no_note_toast`, 4096 for `errors.template`, `notices.nothing_new`, `notices.pdf_too_large` and the other `bot.*`
  texts; `ingest.name` must give a plain file name (not empty, no `/`, not `.` or `..`);
  `bot.note_question` and `bot.no_note_button` must not be empty.

A template that passes these checks can still fail on real values (a long file name, a branch of
an `{% if %}` the example values do not take). Then the run fails with an error naming the key
(exit code 1) before anything is sent. `errors.template` is the exception: if it fails, the
error goes out in a [fixed text](configuration.md#errors) instead.

## Variables

All values are computed for the current time in the config's
[`timezone`](configuration.md#config-file). The *Example* column holds the example values: the
load-time check renders with all of them (14 December 2026, 18:00); the `check-config` preview
uses the current time instead and the examples for all other variables (every template it
shows takes the ones it allows).

The **time variables**, in every template:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `date` | text | The date, `DD.MM.YYYY`. | `14.12.2026` |
| `now` | datetime | The current time, timezone-aware, for custom formats with `now.strftime(…)`. | |
| `iso_week` | text | The ISO calendar week, two digits (`07`). | `51` |
| `iso_year` | number | The year the ISO week belongs to; differs from `year` around New Year (1 January 2027 is in week 53 of 2026). | `2026` |
| `year` | number | The calendar year. | `2026` |
| `month` | text | The month, two digits (`07`). | `12` |
| `day` | text | The day of the month, two digits (`07`). | `14` |

The **file variables**, in the message and the stamp. Together with the time variables they are
the *shared variables*:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `file_name` | text | The PDF's file name without the extension. Tells several posts in one week apart. | `Wochenplan KW51` |
| `pages` | number | The PDF's page count. | `4` |
| `note` | text | A short text the operator gives with the PDF: [`/ingest <text>`](cli.md#ingest-command), [`kita-service ingest --note TEXT`](cli.md#ingest), or the answer to the [question for a note](configuration.md#questions-for-a-note) about a file the folder check found. Empty when none is given, and always for `once`. Test it with `{% if note %}`. | `Sommerfest` |

The stamp's text gets two more:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `page` | number | The number of the page being stamped, from 1. | `1` |
| `caption` | text | The post's message, rendered from `message.template` for the same file and time, note included. Not available in `message.template` itself. | `KW 51/2026 Sommerfest` |

The error message gets two of its own:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `step` | text | The step that failed: `upload`, `fetch`, `render`, `stamp`, `message`, `send` or `schedule` ([what they mean](../how-to/operate/troubleshoot.md)). | `fetch` |
| `error` | text | What went wrong: one line, at most 300 characters, secrets replaced by `***` ([details](configuration.md#errors)). | `list: rclone failed with exit code 3: directory not found` |

The name of an ingested PDF ([`ingest.name`](configuration.md#ingest)) gets two of its own; its
time variables are those of the moment of the ingest:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `original_name` | text | The ingested PDF's file name without the extension, as it was sent in. | `Wochenplan` |
| `ext` | text | The PDF's extension in lower case, with the dot; `.pdf` for a file without one. | `.pdf` |

The question for a note ([`bot.note_question`](configuration.md#questions-for-a-note)) gets
`file_name` and `pages`, but no `note` (it is what the question asks for). Its reminder
(`bot.note_reminder`) gets those and one of its own; the answer to a `/check` that asked about
files (`bot.check_asked`) gets `count`:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `remaining` | text | The time left until the file is posted without a note, in German, rounded to a quarter of an hour (to the minute below one hour). | `6 Stunden` |
| `count` | number | How many new files the `/check` asked about. | `2` |

The notice for a PDF left out of a post
([`notices.pdf_too_large`](configuration.md#pdf-over-the-limit)) gets `file_name` (as above) and
two of its own:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `size` | text | The PDF's size in MB (1,000,000 bytes), one decimal. | `557.0 MB` |
| `limit` | text | Telegram's limit for a document a bot sends, the same way. | `50.0 MB` |

The answer to [`/version`](cli.md#version-command) ([`bot.version`](configuration.md#bot)) gets
one of its own. No other template may use it, so the version never ends up in a post that is
forwarded to the group:

| Variable | Type | Meaning | Example |
|---|---|---|---|
| `version` | text | The running version: `X.Y.Z` for a release, `0.0.0+g<commit>` for a development image, `0.0.0+unknown` for an uninstalled source tree; shown as it is. | `1.4.0` |

`iso_week`, `month` and `day` are text so they keep their leading zero; compare numbers with
`now.isocalendar().week`, `now.month` or `now.day`.

## Length limit

Telegram allows at most **1024 characters** in a caption, so `message.template` must render to
at most that. Characters are counted the way Telegram counts them, in UTF-16 code units: most
emoji count as two. Nothing is ever cut off: a template whose example text is too long is a
configuration error, and a text that is too long at run time fails the run before anything is
sent.

`stamp.text` has no length limit: text that does not fit on the page
[shrinks](configuration.md#stamp) instead.
