# kita-service — weekly group post helper

[![CI](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml/badge.svg)](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Emrys-Merlin/kita-service)](https://github.com/Emrys-Merlin/kita-service/releases/latest)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue)](https://emrys-merlin.github.io/kita-service/)

Once a week, kita-service takes a PDF from pCloud, renders its pages as images, optionally
stamps them, and sends **one Telegram post** to a private chat: the page images as an album with
a short message, followed by the original PDF. From the phone, that post is then forwarded by
hand to a messenger group and to a shared photo album — kita-service deliberately does not post
there itself ([why](docs/explanation/decisions.md)).
A PDF that arrives on the phone first can be sent to the bot with `/ingest`: kita-service uploads
it to pCloud and sends the post back right away; `/check` posts a PDF put into pCloud by hand
without waiting for the weekly check. Before it posts a file the folder check found, the bot asks
for an optional note to add to the message.

> **Status:** feature-complete for the first usable version — every issue on the
> [MVP milestone](https://github.com/Emrys-Merlin/kita-service/milestone/1) is closed. Releases
> are still `0.x`; `1.0.0` marks going live.

## Features

- Weekly check of a pCloud folder (through rclone) on a schedule, with catch-up after downtime
- Page rendering, an optional stamp, and a message text from a Jinja2 template
- One Telegram post per PDF: page albums of at most 10 images, then the PDF
- Never sends the same PDF twice; half-sent posts resume after a restart
- Bot commands `/ingest`, `/check` and `/version`, from the operator's chat only
- Error notifications to the chat, a health endpoint, and a daily backup of the data volume

## Quickstart

kita-service runs as one rootless podman container, started by the systemd Quadlet units in
[`deploy/quadlet/`](deploy/quadlet/) and kept up to date by `podman auto-update`. The
[first deployment](docs/tutorials/first-deployment.md) tutorial walks through the Telegram bot,
the rclone pCloud remote, the units, a dry run and the first post.

## Documentation

The documentation is published at **<https://emrys-merlin.github.io/kita-service/>**:
[tutorials](https://emrys-merlin.github.io/kita-service/tutorials/),
[how-to guides](https://emrys-merlin.github.io/kita-service/how-to/),
[reference](https://emrys-merlin.github.io/kita-service/reference/) and
[explanation](https://emrys-merlin.github.io/kita-service/explanation/). Its source is in
[`docs/`](docs/index.md); preview it locally with `uv run --group docs zensical serve`. Every
merge to `main` republishes it ([how](docs/how-to/develop/publish-docs.md)).

## Contributing

Work is tracked in GitHub issues. Start with [`CLAUDE.md`](CLAUDE.md) (workflow, commands, design
rules).

## License

See [LICENSE](LICENSE).
