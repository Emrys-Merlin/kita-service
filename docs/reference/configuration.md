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

`render.dpi` stops at 300 because Telegram rejects photos whose width plus height exceeds
10000 px, and it recompresses larger photos anyway, so a higher value only costs time.

Each later issue adds its own keys here.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `KITA_LOG_LEVEL` | `INFO` | Log level: `DEBUG`, `INFO`, `WARNING` or `ERROR` (case-insensitive). Logs go to stdout. Any other value is a configuration error (exit code 2). |

## Environment variables set by the container image

These have defaults in the `Containerfile`; override them only if you mount things elsewhere.

| Variable | Default in the image | Meaning |
|---|---|---|
| `KITA_CONFIG` | `/config/config.toml` | Path of the TOML config file. |
| `KITA_DB` | `/data/kita-service.db` | Path of the state database. |
| `KITA_WORK_DIR` | `/data/work` | Where fetched PDFs and rendered pages are kept during a run. |
| `RCLONE_CONFIG` | `/data/rclone.conf` | rclone's own variable: its config file, with the pCloud token. Must be writable — rclone rewrites it when it refreshes the token. |
