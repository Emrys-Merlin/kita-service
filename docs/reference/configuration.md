# Configuration

**Reference** — exact facts to look up.

kita-service reads its behaviour from a TOML config file and its deployment values and secrets
from environment variables.

!!! note "Not written yet"
    The config file and its first keys arrive with [#1](https://github.com/Emrys-Merlin/kita-service/issues/1); each later issue adds its own keys here.
    `config.example.toml` will be included on this page and shows every key with its default.

## Environment variables set by the container image

These have defaults in the `Containerfile`; override them only if you mount things elsewhere.

| Variable | Default in the image | Meaning |
|---|---|---|
| `KITA_CONFIG` | `/config/config.toml` | Path of the TOML config file. |
| `KITA_DB` | `/data/kita-service.db` | Path of the state database. |
| `KITA_WORK_DIR` | `/data/work` | Where fetched PDFs and rendered pages are kept during a run. |
| `RCLONE_CONFIG` | `/data/rclone.conf` | rclone's own variable: its config file, with the pCloud token. Must be writable — rclone rewrites it when it refreshes the token. |
