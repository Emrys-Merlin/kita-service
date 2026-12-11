# CLI

**Reference** — exact facts to look up.

The `kita-service` command. In the container image it is the entrypoint, so
`podman run … ghcr.io/emrys-merlin/kita-service:0 --version` runs `kita-service --version`.

## Global options

| Option | Effect |
|---|---|
| `--help` | Print the usage and exit with 0. |
| `--version` | Print the version (`X.Y.Z` for a release) and exit with 0. CI smoke-tests it against the release version. |

Without a command, `kita-service` prints its usage and exits with 0.

## Commands

!!! note "Not written yet"
    The commands arrive with their issues: `once` (one run now, with `--dry-run` and `--force`)
    with [#1](https://github.com/Emrys-Merlin/kita-service/issues/1), `check-config` with [#1](https://github.com/Emrys-Merlin/kita-service/issues/1), `run` (the long-running service) and `health` with [#8](https://github.com/Emrys-Merlin/kita-service/issues/8),
    `ingest` (upload a local PDF to pCloud and post it) with
    [#11](https://github.com/Emrys-Merlin/kita-service/issues/11).

## Bot commands

!!! note "Not written yet"
    `/ingest` — sent as the caption of a PDF in the operator's chat — arrives with
    [#12](https://github.com/Emrys-Merlin/kita-service/issues/12).
