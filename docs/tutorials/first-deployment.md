# First deployment

**Tutorial** — a lesson that takes you from start to finish.

In this tutorial we take a machine with podman to a running kita-service: we create its Telegram
bot, connect it to pCloud, install its systemd units, look at a dry run, get the first post in
Telegram, and send the bot a PDF from the phone.

Every step says what to type and what you should see. Allow about 45 minutes.

## What you need

- A **Linux machine that runs all the time**, with internet access, **podman ≥ 5.0** and systemd
  (for example Debian 13, which has podman 5.4). A small VM or a home server is plenty.
  Installing the machine and podman is not part of this tutorial; see
  [podman's installation guide](https://podman.io/docs/installation).
- A **user account** on it that runs kita-service, with `sudo` rights for one command
  (`loginctl enable-linger`). A dedicated user is a good idea. Every command below runs as this
  user, in a real login session (SSH, or `sudo machinectl shell USER@`; `sudo -u` and `su` give no
  `systemctl --user`).
- **Telegram** on your phone.
- A **pCloud account** with a folder for the PDFs, and a **computer with a web browser** and
  [rclone](https://rclone.org/install/) installed, to log in to pCloud once.

## What we are building

At the end, one rootless podman container, `kita-service`, runs as your user. It checks the pCloud
folder once a week, asks you in your Telegram chat for a short note about every new PDF, and then
sends that PDF to the chat as one post. Its bot also takes a PDF you send it from the phone
(`/ingest`), and checks the folder at once when you ask it to (`/check`).

- **Quadlet.** We do not type long `podman run` commands for the service. We copy two short unit
  files into `~/.config/containers/systemd/`, and systemd turns them into services. So we start
  and stop kita-service with `systemctl --user` and read its log with `journalctl --user`.
- **Lingering.** Your user's systemd normally runs only while you are logged in. Lingering starts
  it at boot, so kita-service runs without anyone logged in.
- **One volume.** The state database, the work files and rclone's config live in the volume
  `kita-service-data`, which outlives the container. The config file is a plain directory on the
  host, mounted read-only.

The units, the files and where they go are listed in the
[deployment units reference](../reference/deployment-units.md); the
[decisions](../explanation/decisions.md) explain why it is built this way.

We use the image `ghcr.io/emrys-merlin/kita-service:0` throughout.

!!! note "If the image is not public"

    If `podman pull ghcr.io/emrys-merlin/kita-service:0` says `unauthorized`, log in to the
    registry first, with a GitHub token that may read packages, and store the login where
    `podman auto-update` finds it later as well:

    ```bash
    podman login --authfile ~/.config/containers/auth.json ghcr.io
    ```

## 1. Create the Telegram bot

On your phone, open a chat with [@BotFather](https://t.me/BotFather) and send `/newbot`. Answer
its two questions: a display name (anything, e.g. `Newsletter`) and a username that ends in `bot`.
BotFather answers with the bot's **token**, a line like

```text
123456789:AAH…
```

Keep it like a password: whoever has it can act as the bot.

Now find **your chat ID**, the chat the posts go to. Open a chat with your new bot (BotFather's
answer links to it), tap **Start**, and send it any message, e.g. `hello`. Then, on the machine,
ask Telegram for the bot's updates (put your token after `bot`, without a space):

```bash
curl -s "https://api.telegram.org/bot123456789:AAH…/getUpdates"
```

The answer is JSON. Find your message in it; the number after `"chat":{"id":` is your chat ID:

```text
{"ok":true,"result":[{"update_id":…,"message":{…,"chat":{"id":987654321,"first_name":…
```

Note both values; they go into the env file in step 3.

If `result` is empty (`[]`), send the bot another message and ask again.

!!! note "The bot answers only this chat"

    kita-service sends its posts, questions and error messages to this chat ID, and acts only on
    messages from it: it ignores everyone else without answering.

    Reading `getUpdates` by hand, as above, works only while the service is not running. Once it
    runs, it polls the bot for your commands and answers itself, and Telegram refuses a second
    reader (`409 Conflict`).

## 2. Connect pCloud

kita-service reaches pCloud through an rclone *remote*: an entry in rclone's config file with the
pCloud login. The file lives on the data volume, writable, because rclone rewrites it whenever it
refreshes the login token.

First create the volume:

```bash
podman volume create kita-service-data
```

It prints `kita-service-data`.

Now run `rclone config` **inside kita-service's image**, with the volume mounted. The image's user
then writes the config file straight to the volume, as the owner that needs to rewrite it later.
The first run downloads the image, which takes a moment:

```bash
podman run --rm -it -v kita-service-data:/data --entrypoint rclone \
  ghcr.io/emrys-merlin/kita-service:0 config
```

Answer the questions (rclone's wording differs a little between versions):

1. `n` for a new remote, and the name `pcloud`.
2. As the storage type, type `pcloud`.
3. Leave `client_id` and `client_secret` empty (press ++enter++), and answer `n` to editing the
   advanced config.
4. To `Use web browser to automatically authenticate rclone with remote?` answer **`n`**: the
   machine has no browser. rclone now asks you to run `rclone authorize "pcloud"` on a machine
   that has one and waits for the result.
5. On your computer with the browser, run

    ```bash
    rclone authorize "pcloud"
    ```

    A browser window opens; log in to pCloud and allow access. The terminal then prints a token
    between `Paste the following into your remote machine --->` and `<---End paste`. Copy it,
    and paste it into the waiting `rclone config` on the machine.

6. Confirm the remote with `y`, then leave with `q`.

Check that the remote works. This lists the folders at the top of your pCloud:

```bash
podman run --rm -v kita-service-data:/data --entrypoint rclone \
  ghcr.io/emrys-merlin/kita-service:0 lsd pcloud:
```

You should see your folders, one per line. Note the path of the folder the PDFs arrive in,
relative to the top, e.g. `Documents/Newsletter`. Then check that the config file belongs to the
image's user, `kita`:

```bash
podman run --rm -v kita-service-data:/data --entrypoint ls \
  ghcr.io/emrys-merlin/kita-service:0 -l /data
```

```text
-rw------- 1 kita kita 512 Dec 13 10:02 rclone.conf
```

??? tip "You already have an rclone.conf with a pCloud remote"

    Copy it onto the volume through a throwaway container instead of running `rclone config`.
    The container's user writes the file, so it gets the right owner:

    ```bash
    podman run --rm -i -v kita-service-data:/data --entrypoint sh \
      ghcr.io/emrys-merlin/kita-service:0 -c 'umask 077 && cat > /data/rclone.conf' \
      < rclone.conf
    ```

    Do not copy it into the volume's directory on the host with `cp`: rootless podman maps the
    container's users to other user IDs on the host, and the file would belong to the wrong user
    inside the container — rclone could read it but not save a refreshed token.
    The copied file holds every remote of the original; a file with just the pCloud remote is
    tidier.

## 3. Install the files

Get the unit files and the example config from kita-service's repository (if the repository is
private for you, clone it with your GitHub credentials, or copy the files from `deploy/quadlet/`
and `config.example.toml` over by hand):

```bash
git clone https://github.com/Emrys-Merlin/kita-service.git ~/kita-service-src
mkdir -p ~/.config/containers/systemd ~/kita-service/config
cp ~/kita-service-src/deploy/quadlet/kita-service.container \
   ~/kita-service-src/deploy/quadlet/kita-service-data.volume ~/.config/containers/systemd/
cp ~/kita-service-src/deploy/quadlet/kita-service.env.example ~/kita-service/kita-service.env
cp ~/kita-service-src/config.example.toml ~/kita-service/config/config.toml
chmod 600 ~/kita-service/kita-service.env
ls ~/.config/containers/systemd
```

`ls` lists two files:

```text
kita-service-data.volume  kita-service.container
```

Now fill in the env file:

```bash
nano ~/kita-service/kita-service.env
```

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to the values from step 1, keep
`KITA_RCLONE_REMOTE=pcloud:` (with the colon) if you named the remote `pcloud`, and set
`KITA_RCLONE_PATH` to the folder from step 2, e.g. `KITA_RCLONE_PATH=Documents/Newsletter`. No
quotes, no spaces around `=`. Every variable is described in the
[configuration reference](../reference/configuration.md#environment-variables).

We keep `config.toml` as it is for now. Its defaults: the weekly check runs on **Sunday at
18:00** (Europe/Berlin), it asks for a note about each new PDF before posting it, the post's text
is the calendar week (`KW 50/2026`, followed by the note if you give one), and the page images
are not stamped. Everything in it is described in the
[configuration reference](../reference/configuration.md#config-file); you can change it later
([Change the config](../how-to/operate/change-config.md)).

Let kita-service check the config and the env file:

```bash
podman run --rm --env-file ~/kita-service/kita-service.env -v ~/kita-service/config:/config:ro \
  ghcr.io/emrys-merlin/kita-service:0 check-config
```

It ends like this (with your folder and today's dates):

```text
Source: files matching '*.pdf' in pcloud:Documents/Newsletter, modified since 2026-11-29 10:05 CET (14 day(s))
…
Telegram: page images, then the PDF (left out if over 50.0 MB); bot and chat set
Ingest: Wochenplan.pdf is stored as '2026-KW50_Wochenplan.pdf' in the base folder (a counter is added on a name clash)
Schedule: weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h, retry every 30m, tick 1m
Bot: on in run: /ingest, /check, /help, /version; long polling with timeout 50s; the folder check asks for a note first, reminds after 6h, posts without one after 12h
Next scheduled check: 2026-12-20 18:00 CET
Health endpoint: port 8081, path /health
Log level: INFO
Config OK: /config/config.toml
```

If a line names a problem instead (`TELEGRAM_BOT_TOKEN …`, `KITA_RCLONE_REMOTE not set`), fix the
env file and run it again.

Finally, let systemd read the units, and turn on lingering so they start at boot:

```bash
systemctl --user daemon-reload
sudo loginctl enable-linger "$USER"
systemctl --user status kita-service
```

`status` shows `Loaded: … generated` and `Active: inactive (dead)`: systemd knows the service, and
it is not running yet. (Units made by Quadlet cannot be `enable`d; the `[Install]` section of
`kita-service.container` already starts it at boot.)

## 4. Look at a dry run

Before kita-service posts anything, let us see what it would post. **The first check takes every
PDF in the folder that was modified within the last 14 days**
([`source.max_age_days`](../reference/configuration.md#file-selection)), one post each, oldest
first — not only the newest one.

A dry run does everything except sending: it fetches the files, renders their pages and writes
the result to a folder, and it records nothing. We run it in a throwaway container with the same
files and volume as the service:

```bash
podman run --rm --env-file ~/kita-service/kita-service.env \
  -v ~/kita-service/config:/config:ro -v kita-service-data:/data \
  ghcr.io/emrys-merlin/kita-service:0 once --dry-run --out /data/dry-run
```

It prints what it found and what it would post, for example with two recent PDFs:

```text
Dry run: 2 file(s) on the remote
Fetched KW49.pdf (18742 bytes, modified 2026-12-04 10:12 CET)
  sha256 b873f108…
Fetched KW50.pdf (27920 bytes, modified 2026-12-11 09:30 CET)
  sha256 ce113e38…
Dry run: 2 page(s) from /data/work/KW49.pdf written to /data/dry-run/KW49/
…
Dry run: plan (/data/dry-run/KW49/plan.txt):
  album 1: pages 1-2, with caption
  document: KW49.pdf
  caption:
    KW 50/2026
Dry run: KW49.pdf: would post
…
Dry run: KW50.pdf: would post
Dry run: KW49.pdf: would ask for a note first (in run's folder check; once posts without asking)
Dry run: KW50.pdf: would ask for a note first (in run's folder check; once posts without asking)
```

The last two lines say what the service does differently from this command: before it posts a
file, it asks you for a note about it. We get to those questions in step 5.

`nothing new` instead means no PDF in the folder matches: check `KITA_RCLONE_PATH`, and that the
PDFs are in that folder itself, not in a subfolder.

To look at the rendered pages, copy them out of the volume. The files in it belong to the
container's user, so we copy them with `podman unshare`, which runs a command inside podman's
user namespace, where your user may read them:

```bash
DATA=$(podman volume inspect kita-service-data --format '{{.Mountpoint}}')
podman unshare cp -r "$DATA/dry-run" ~/kita-service-dry-run
ls ~/kita-service-dry-run/*
```

`ls` shows one folder per PDF, each with `page-1.jpg`, `page-2.jpg`, …, `message.txt` and
`plan.txt`. Copy the folder to your computer (e.g. `scp -r machine:kita-service-dry-run .`) and
open the pages in an image viewer: these are the images the post would carry.

**Every PDF listed with `would post` is new to the first real check.** The service's check does
not post them at once: it sends you **one question per PDF** — two questions in the example above —
and posts each PDF after your answer. You can answer them (step 5 shows how), or let them be:
after 12 hours ([`bot.note_timeout`](../reference/configuration.md#questions-for-a-note)) each
PDF is posted without a note. To get fewer questions:

- If a PDF should not be posted at all (an old issue still within 14 days), move it out of the
  base folder in pCloud — for example into a subfolder, which kita-service does not look into —
  and run the dry run again.
- Or lower `max_age_days` in the `[source]` section of `~/kita-service/config/config.toml` for
  the first start, for example to `3`, and run the dry run again. `check-config` now warns that
  the limit is shorter than one week plus the catch-up window; for the first start that is
  expected. Files left out by the lower limit are not remembered, so set it back to `14` only
  once they are older than 14 days, or the next check asks about them after all
  ([Change the config](../how-to/operate/change-config.md)).
- Or post them all at once, without questions, with `once` (step 6), if the service waits for
  next Sunday after its start (step 5 says when it does not).

Clean up when you are done:

```bash
podman unshare rm -r "$DATA/dry-run"
rm -r ~/kita-service-dry-run
```

## 5. Start the service

```bash
systemctl --user start kita-service
```

The command returns once the service is up and healthy, usually within a minute. Then:

```bash
systemctl --user status kita-service
podman ps
```

`status` shows `Active: active (running)`; `podman ps` lists the container `kita-service` with
the status `Up … (healthy)`. Ask the service itself:

```bash
podman healthcheck run kita-service && echo healthy
podman exec kita-service kita-service health
```

The first ends with `healthy` (podman's check passed), the second prints
`up (HTTP 200, version …)`.

Now the log:

```bash
journalctl --user -u kita-service -e
```

Near the end:

```text
… INFO kita_service.cli: kita-service … starting: weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h
… INFO kita_service.health: health endpoint on port 8081, path /health
… INFO kita_service.bot: bot polling Telegram (timeout 50s), answering chat 987654321 only
```

The last line says the bot is reading your chat, with your chat ID. Telegram keeps a bot's
messages for a day until a reader takes them: if you tapped **Start** in step 1 less than a day
ago, the bot now answers that `/start` with its help text. Your `hello` gets no answer; the bot
answers only its commands.

!!! note "Started between Sunday 18:00 and Tuesday 18:00?"

    Then this week's check is still due — it may run up to 48 hours late (the *catch-up*) — and
    the service runs it right away. Within a minute, the bot sends one question for each PDF from
    the dry run, oldest first: a photo of its page 1, the caption

    ```text
    Neue Datei: KW49 (2 Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe auf „Ohne Notiz“.
    ```

    and a button **Ohne Notiz** below it. The log says
    `weekly check for 2026-W50 completed: 0 file(s) posted, 2 asked about`: the check is done,
    and the posts follow your answers. Answer each question:

    - Tap **Ohne Notiz**: the post follows, its text `KW 50/2026`.
    - Or reply to the question (swipe it to the left, or long-press it and choose *Reply*) with a
      short text, e.g. `Sommerfest`: the post follows, its text `KW 50/2026 Sommerfest`.

    The button disappears once a question is answered. A question you leave alone gets one
    reminder after 6 hours, and its PDF is posted without a note after 12 hours. More on the
    answers: [Answer the question for a note](../how-to/operate/check-folder-now.md#answer-the-question-for-a-note).

    Started at any other time, the service waits for the next Sunday 18:00 (the
    `Next scheduled check` of `check-config`) and asks its questions then. It does not report the
    weeks before its first start as missed.

Finally, let kita-service update itself. `podman auto-update` pulls new releases and restarts the
container; a timer runs it daily:

```bash
systemctl --user enable --now podman-auto-update.timer
systemctl --user list-timers
```

The list contains `podman-auto-update.timer` with its next run, around midnight. What that
covers: [Upgrade](../how-to/operate/upgrade.md).

## 6. Post now (optional)

We do not have to wait until Sunday for the first post. This runs the same check as the weekly
one, once, inside the running container — but `once` **never asks for a note**: it posts every
new PDF right away, without one.

```bash
podman exec kita-service kita-service once
```

For each new PDF it prints what it does and ends with a line like

```text
Sent KW50.pdf: 4 message(s)
```

(three page images and the PDF). On your phone, the bot's chat shows the post: the pages as an
album with `KW 50/2026` as its text, then the PDF. Forward it from there.

The posted PDFs are recorded, so Sunday's check neither asks about them nor posts them again.
Run the command a second time: it prints `nothing new`. It prints `nothing new` right away, too,
if the service already asked about the PDFs in step 5: those are answered in the chat, not here.

## 7. Send a PDF to the bot

Most weeks the PDF reaches your phone first, as an e-mail attachment or in a chat. Then you send
it to the bot instead of putting it into pCloud yourself.

On your phone, open the bot's chat and send `/help`. The bot answers with a short guide to its
commands, in German.

Now share a PDF to the bot's chat, **as a file** (not as a photo), and write
`/ingest Sommerfest` as its caption: `/ingest`, and after it a note for the post's text (or just
`/ingest` for none). The bot answers `PDF erhalten, wird hochgeladen …`, and a few seconds later:

- the bot sends the usual post, without a question — the note came with the command: the pages
  as an album with the text `KW 50/2026 Sommerfest`, then the PDF;
- the PDF appears in your pCloud folder, as `2026-KW50_` followed by its original name (check it
  in the pCloud app);
- the next weekly check does not ask about it or post it again, because its content was already
  posted.

Send one of the PDFs that were already posted, with `/ingest`, and the bot answers
`Diese PDF wurde schon am … gesendet. Mit /ingest force schicke ich sie noch einmal.` instead:
nothing is uploaded or sent. `/ingest force` would upload and post it again.

The other way round, a PDF that you put into the pCloud folder yourself (with the pCloud app, for
example) waits for the next weekly check. To get its post now, send `/check`: the bot answers
`Suche nach neuen Dateien …` at once, asks the question from step 5 for each new PDF, then answers
`Eine neue Datei gefunden. Der Beitrag kommt, sobald du die Frage dazu beantwortet hast.`; the
post follows your answer. With nothing new in the folder, it answers `Keine neuen Dateien.`

Messages from anyone else, and from other chats, are ignored without an answer.

## What we did

We created a Telegram bot and found our chat with it, connected kita-service to pCloud through an
rclone remote on its data volume, installed the Quadlet units so that systemd starts kita-service
at boot and podman keeps it up to date, looked at a dry run, got the first post, and sent the bot
a PDF from the phone.

## Next steps

- From the phone: [ingest a PDF](../how-to/operate/ingest-from-phone.md) with `/ingest`, and
  [post a file you put into the folder](../how-to/operate/check-folder-now.md) with `/check`,
  with all of the bot's answers.
- Everyday operation: [upgrade](../how-to/operate/upgrade.md),
  [roll back](../how-to/operate/rollback.md),
  [change the config](../how-to/operate/change-config.md),
  [back up the data volume every day](../how-to/operate/backup.md), and
  [troubleshoot](../how-to/operate/troubleshoot.md) when a message in the chat says something
  failed.
- How a week runs, with the questions for a note, catch-up and the "nothing new" notice:
  [the weekly run](../explanation/weekly-run.md).
- Every command and setting of the bot: [bot commands](../reference/cli.md#bot-commands) and
  [the `[bot]` config](../reference/configuration.md#bot).
