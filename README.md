# kita-service — weekly group post helper

[![CI](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml/badge.svg)](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Emrys-Merlin/kita-service)](https://github.com/Emrys-Merlin/kita-service/releases/latest)

Once a week, kita-service takes a PDF from pCloud, renders its pages as images, optionally
stamps them, and sends **one Telegram post** to a private chat: the page images as an album with
a short message, followed by the original PDF. From the phone, that post is then forwarded by
hand to a messenger group and to a shared photo album — kita-service deliberately does not post
there itself ([why](docs/explanation/decisions.md)).
A PDF that arrives on the phone first can be sent to the bot with `/ingest`: kita-service uploads
it to pCloud and sends the post back right away; `/check` posts a PDF put into pCloud by hand
without waiting for the weekly check.

> **Status:** bootstrap. The pipeline is being built issue by issue on the
> [MVP milestone](https://github.com/Emrys-Merlin/kita-service/milestones).

## Quickstart

kita-service runs as one rootless podman container, started by the systemd Quadlet units in
[`deploy/quadlet/`](deploy/quadlet/) and kept up to date by `podman auto-update`. The
[first deployment](docs/tutorials/first-deployment.md) tutorial walks through the Telegram bot,
the rclone pCloud remote, the units, a dry run and the first post.

## Documentation

Everything else is in [`docs/`](docs/index.md):
[tutorials](docs/tutorials/index.md),
[how-to guides](docs/how-to/index.md),
[reference](docs/reference/index.md) and
[explanation](docs/explanation/index.md). They form a docs site (`uv run --group docs zensical
serve`); publishing it to GitHub Pages is off and can be
[switched on](docs/how-to/develop/publish-docs.md).

## Contributing

Work is tracked in GitHub issues. Start with [`CLAUDE.md`](CLAUDE.md) (workflow, commands, design
rules).

## License

See [LICENSE](LICENSE).
