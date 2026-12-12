# CLI

**Reference** — exact facts to look up.

The `kita-service` command. In the container image it is the entrypoint, so
`podman run … ghcr.io/emrys-merlin/kita-service:0 --version` runs `kita-service --version`.

## Global options

| Option | Effect |
|---|---|
| `--help` | Print the usage and exit with 0. |
| `--version` | Print the version (`X.Y.Z` for a release) and exit with 0. CI smoke-tests it against the release version. |

Without a command, `kita-service` prints its usage and exits with 2.

## Commands

### `once`

```sh
kita-service once [--dry-run] [--pdf PATH] [--out DIR]
```

Run the pipeline once.

| Option | Effect |
|---|---|
| `--dry-run` | Render the pages and write them to `--out`; send nothing and record nothing. |
| `--pdf PATH` | The PDF to render. Required in this version; later issues make it optional (the PDF is then fetched from pCloud). |
| `--out DIR` | Folder for the rendered pages. Default `out/`. Created if missing. |

Before rendering, `page-*.jpg` files already in `DIR` are removed; other files stay. The pages are
written as `page-N.jpg` in page order, and the command prints their names. pdftoppm pads the
number to the width of the page count (`page-01.jpg` … `page-12.jpg` for 12 pages).
Rendering is set by [`render.dpi` and `render.jpeg_quality`](configuration.md#config-file).

Without `--dry-run` the command exits with code 2 and "sending is not implemented yet". Fetching
the PDF from pCloud arrives with [#2](https://github.com/Emrys-Merlin/kita-service/issues/2),
sending with [#5](https://github.com/Emrys-Merlin/kita-service/issues/5).

### `check-config`

```sh
kita-service check-config
```

Load the [config file](configuration.md#config-file) and print the resolved config path,
timezone, DPI, JPEG quality and log level, then `Config OK`. Exits with 2 if the config is
invalid.

### Coming later

`run` (the long-running service) and `health` arrive with
[#8](https://github.com/Emrys-Merlin/kita-service/issues/8), `ingest` (upload a local PDF to
pCloud and post it) with [#11](https://github.com/Emrys-Merlin/kita-service/issues/11).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. |
| 1 | Runtime failure, for example `pdftoppm` is missing or failed. |
| 2 | Configuration or usage error, for example a bad config file, a missing `--pdf`, or a command that is not implemented yet. |

## Bot commands

!!! note "Not written yet"
    `/ingest` — sent as the caption of a PDF in the operator's chat — arrives with
    [#12](https://github.com/Emrys-Merlin/kita-service/issues/12).
