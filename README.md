# kita-service — weekly group post helper

[![CI](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml/badge.svg)](https://github.com/Emrys-Merlin/kita-service/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Emrys-Merlin/kita-service)](https://github.com/Emrys-Merlin/kita-service/releases/latest)
[![Docs](https://github.com/Emrys-Merlin/kita-service/actions/workflows/docs.yml/badge.svg)](https://emrys-merlin.github.io/kita-service/)

Once a week, kita-service takes a PDF from pCloud, renders its pages as images, optionally
stamps them, and sends **one Telegram post** to a private chat: the page images as an album with
a short message, followed by the original PDF. From the phone, that post is then forwarded by
hand to a messenger group and to a shared photo album — kita-service deliberately does not post
there itself ([why](https://emrys-merlin.github.io/kita-service/explanation/decisions/)).
A PDF that arrives on the phone first can be sent to the bot with `/ingest`: kita-service uploads
it to pCloud and sends the post back right away.

> **Status:** bootstrap. The pipeline is being built issue by issue on the
> [MVP milestone](https://github.com/Emrys-Merlin/kita-service/milestones).

## Quickstart

kita-service runs as one rootless podman container, started by systemd Quadlet units. The
[first deployment](https://emrys-merlin.github.io/kita-service/tutorials/first-deployment/)
tutorial walks through the Telegram bot, the rclone pCloud remote and the units.

## Documentation

Everything else is on the docs site, **<https://emrys-merlin.github.io/kita-service/>**:
[tutorials](https://emrys-merlin.github.io/kita-service/tutorials/),
[how-to guides](https://emrys-merlin.github.io/kita-service/how-to/),
[reference](https://emrys-merlin.github.io/kita-service/reference/) and
[explanation](https://emrys-merlin.github.io/kita-service/explanation/).

## Contributing

Work is tracked in GitHub issues. Start with [`CLAUDE.md`](CLAUDE.md) (workflow, commands, design
rules).

## License

See [LICENSE](LICENSE).
