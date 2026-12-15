# Deployment units

**Reference** — exact facts to look up.

The Quadlet units, the env file, the volume and the container image tags.

kita-service runs as one rootless podman container, defined by the
[Quadlet](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html) files in
[`deploy/quadlet/`](https://github.com/Emrys-Merlin/kita-service/tree/main/deploy/quadlet). They
are written for rootless podman ≥ 5.0 (`Notify=healthy` needs it), installed in
`~/.config/containers/systemd/` of the user that runs the container. Installing them is part of
[First deployment](../tutorials/first-deployment.md). An optional daily backup adds a second,
one-shot container and a systemd timer ([Back up and restore](../how-to/operate/backup.md)).

## Host layout

Where [First deployment](../tutorials/first-deployment.md) puts things. The
[operate how-to guides](../how-to/operate/upgrade.md) assume this layout; if yours differs,
adjust their paths.

| What | Where |
|---|---|
| User running kita-service | any user, with lingering enabled (`loginctl enable-linger`); commands need a login session (SSH or `machinectl shell USER@`; `sudo -u` and `su` give no `systemctl --user`) |
| Clone of this repo | `~/kita-service-src/` — source of the unit files and `config.example.toml` |
| Quadlet units | `~/.config/containers/systemd/` (`kita-service.container`, `kita-service-data.volume`; with the backup also `kita-service-backup.container`) |
| Backup timer (optional) | `~/.config/systemd/user/kita-service-backup.timer` |
| Backups (optional) | `~/kita-service/backups/`, mode `700` — one folder per backup, see [`backup`](cli.md#backup) |
| Env file | `~/kita-service/kita-service.env`, mode `600` — see [`kita-service.env.example`](#kita-serviceenvexample) |
| Config file | `~/kita-service/config/config.toml`; mounted at `/config` |
| Named volume | `kita-service-data` under `~/.local/share/containers/storage/volumes/` — see [Volumes and mounts](#volumes-and-mounts) |
| Registry login (only if the image is not public) | `~/.config/containers/auth.json` |

`~` is the home directory of that user.

## Files

| File | Defines | systemd service |
|---|---|---|
| `kita-service.container` | the container `kita-service` | `kita-service.service` |
| `kita-service-data.volume` | the named volume `kita-service-data` | `kita-service-data-volume.service` |
| `kita-service-backup.container` | the one-shot backup container `kita-service-backup` (optional) | `kita-service-backup.service` |
| `kita-service-backup.timer` | a plain systemd timer, not a Quadlet unit; starts the backup daily (optional) | `kita-service-backup.timer` |
| `kita-service.env.example` | template of the env file `~/kita-service/kita-service.env`; not a unit | — |

`kita-service.service` has `WantedBy=default.target`, so it starts with the user's systemd
instance (at boot, with lingering enabled), and it pulls in the volume's service. Units generated
by Quadlet cannot be `systemctl enable`d; the `[Install]` section is what starts them.

### `kita-service.container`

```ini
--8<-- "deploy/quadlet/kita-service.container"
```

| Setting | Value |
|---|---|
| `Description` | `kita-service (weekly group post helper)` |
| `ContainerName` | `kita-service` (so `podman exec kita-service kita-service …` works) |
| `Image` | `ghcr.io/emrys-merlin/kita-service:0` — the major tag, see [Image tags](#image-tags) |
| `AutoUpdate` | `registry` |
| `EnvironmentFile` | `%h/kita-service/kita-service.env` |
| `Volume` | `%h/kita-service/config:/config:ro` |
| `Volume` | `kita-service-data.volume:/data` |
| `PublishPort` | commented out: `127.0.0.1:8081:8081` |
| `HealthCmd` | `kita-service health` |
| `HealthInterval` | `30s` |
| `HealthTimeout` | `15s` |
| `HealthRetries` | `3` |
| `HealthStartPeriod` | `2m` |
| `Notify` | `healthy` |
| `Restart` / `RestartSec` | `always` / `10` |
| `TimeoutStartSec` | `900` (pulling the image and waiting for the first healthy check) |

`%h` is the home directory of the user running the units. The container runs the image's default
command, [`kita-service run`](cli.md#run).

- **Health check.** [`kita-service health`](cli.md#health) asks the
  [health endpoint](health-endpoint.md) inside the container, so no port needs to be published.
  Failed checks within the first 2 minutes do not count. An unhealthy container is not restarted
  (no `HealthOnFailure=`); it shows as `unhealthy` in `podman ps`.
- **Started means healthy.** `Notify=healthy` makes `kita-service.service` count as started only
  once a check passed: until then `systemctl --user start` / `restart kita-service` waits (at most
  `TimeoutStartSec`; then the start fails and the unit restarts after `RestartSec`), and
  `podman auto-update` rolls back an image whose unit does not get healthy in that time. The
  service is healthy once its first tick has finished, which is right after the start.
- **Exits.** `kita-service run` exits with 2 at once on a bad config or a missing required
  variable; `Restart=always` then tries again every 10 s, and the log shows the error.
- **Published port.** `PublishPort=` is off. Uncomment it to reach `GET /health` from the host or
  an external monitor; publish it on one host address only (`127.0.0.1`, or an address in a
  private network or VPN), as the endpoint has no authentication. The port must match
  [`KITA_HEALTH_PORT`](configuration.md#environment-variables).

### `kita-service-data.volume`

```ini
--8<-- "deploy/quadlet/kita-service-data.volume"
```

| Setting | Value |
|---|---|
| `VolumeName` | `kita-service-data` (without it, Quadlet would name it `systemd-kita-service-data`) |

The service runs `podman volume create --ignore kita-service-data`, so a volume created by hand
before (as in [First deployment](../tutorials/first-deployment.md#2-connect-pcloud)) is used as
it is.

### `kita-service-backup.container`

```ini
--8<-- "deploy/quadlet/kita-service-backup.container"
```

| Setting | Value |
|---|---|
| `Description` | `kita-service backup (state database and rclone.conf)` |
| `ContainerName` | `kita-service-backup` |
| `Image` | `ghcr.io/emrys-merlin/kita-service:0` — the same image and tag as `kita-service.container`. No `AutoUpdate`: auto-update only looks at running containers; the next backup runs on the image it pulled for `kita-service`. |
| `User` | `0` |
| `Exec` | `backup /backup --keep 14` — [`kita-service backup`](cli.md#backup), keeping 14 backups |
| `Volume` | `kita-service-data.volume:/data:ro` |
| `Volume` | `%h/kita-service/backups:/backup` |
| `Network` | `none` |
| `Type` | `oneshot` |
| `ExecStartPre` | `mkdir -p %h/kita-service/backups` (the folder must exist before the container starts) |
| `TimeoutStartSec` | `900` (pulling the image if it is not there) |

No `[Install]` section: the timer starts it. `systemctl --user start kita-service-backup` runs a
backup at once and returns when it is done; the container is removed afterwards.

- **User.** In a rootless container, root is the host user that runs the units. So the backups
  in `~/kita-service/backups/` belong to that user on the host and can be copied off without
  `podman unshare`, and the backup can read the files of the image's user `kita` on the volume.
- **Read-only volume.** The data volume is mounted read-only: the backup cannot change the live
  data. It runs next to `kita-service`; SQLite's online backup takes a consistent snapshot while
  the service runs.
- **Retention.** Change `--keep` in `Exec=` to keep more or fewer backups.

### `kita-service-backup.timer`

```ini
--8<-- "deploy/quadlet/kita-service-backup.timer"
```

| Setting | Value |
|---|---|
| `Description` | `Daily backup of kita-service's data volume` |
| `OnCalendar` | `*-*-* 23:30:00` — daily at 23:30, host time |
| `Persistent` | `true` — a backup missed while the machine was off runs at the next boot |
| `WantedBy` | `timers.target` |

It starts `kita-service-backup.service`, the service of the same name. Quadlet does not handle
timers, so the file goes to `~/.config/systemd/user/`, not next to the Quadlet units, and is
enabled with `systemctl --user enable --now kita-service-backup.timer`. 23:30 is shortly before
`podman-auto-update.timer` (daily, around midnight), so the newest backup is always one from
before an update.

### Volumes and mounts

| Host side | Container | Holds |
|---|---|---|
| volume `kita-service-data` | `/data`, writable | `kita-service.db` (the [state database](state-database.md)), `work/` (fetched PDFs and rendered pages) and `rclone.conf` (the rclone remote with the pCloud login). |
| directory `~/kita-service/config` | `/config`, read-only | `config.toml`, and a font file if [`stamp.font`](configuration.md#stamp) points there |
| directory `~/kita-service/backups` | `/backup` in `kita-service-backup` only, writable | the [backups](cli.md#backup); the data volume is mounted read-only there |

The paths inside the container come from the
[image's environment](configuration.md#environment-variables-set-by-the-container-image).
`rclone.conf` must stay on the writable volume and belong to the image's user (`kita`, UID 1000
inside the container): rclone rewrites it whenever it refreshes the pCloud token. Rootless podman
maps the container's users to subordinate user IDs on the host, so a file copied into the volume
from the host belongs to the wrong user inside; write it from a container instead
([First deployment](../tutorials/first-deployment.md#2-connect-pcloud)).

The named volume is created on the first start of its service (or by hand) and is not removed by
stopping or removing the container.

### `kita-service.env.example`

```ini
--8<-- "deploy/quadlet/kita-service.env.example"
```

Copied to `~/kita-service/kita-service.env` (mode `600`). Format: `KEY=value`, one per line, no
quotes, no spaces around `=`.

| Variable | In the example |
|---|---|
| `TELEGRAM_BOT_TOKEN` | set, placeholder |
| `TELEGRAM_CHAT_ID` | set, placeholder |
| `KITA_RCLONE_REMOTE` | `pcloud:` |
| `KITA_RCLONE_PATH` | empty (the remote's root) |
| `KITA_LOG_LEVEL` | commented out, `INFO` |
| `KITA_HEALTH_PORT` | commented out, `8081` |

`KITA_CONFIG`, `KITA_DB`, `KITA_WORK_DIR` and `RCLONE_CONFIG` are not in the env file: the image
sets them to paths on the mounts above. All variables:
[Configuration](configuration.md#environment-variables).

## Container image

`ghcr.io/emrys-merlin/kita-service`, built from
[`Containerfile`](https://github.com/Emrys-Merlin/kita-service/blob/main/Containerfile).

### Image tags

Every release `vX.Y.Z` pushes the same image under these tags:

| Tag | Example (`v0.4.2`) | Points to |
|---|---|---|
| `X.Y.Z` | `0.4.2` | exactly this release |
| `X.Y` | `0.4` | the latest release of `0.4` |
| `X` | `0` | the latest release of major version `0` |
| `latest` | `latest` | the latest release |
| commit SHA | full 40-character SHA | the image built from that commit of `main` |

Deployments follow the major tag (`:0` before going live, `:1` after), not `latest`:
`podman auto-update` then pulls new minor and patch releases but never a new major version.
A new major version means editing `Image=` in `kita-service.container`. `release:none` merges
push no image. How releases are made: [Release](../how-to/develop/release.md).

### Image presets

| Preset | Value |
|---|---|
| `ENTRYPOINT` | `kita-service` |
| `CMD` | `run` |
| Environment | `KITA_CONFIG`, `KITA_DB`, `KITA_WORK_DIR`, `RCLONE_CONFIG` — see [Configuration](configuration.md#environment-variables-set-by-the-container-image) |
| `VOLUME` | `/config`, `/data` |
| `USER` | `kita` (UID 1000, GID 1000); owns `/data` |
| `WORKDIR` | `/app` |
| `PYTHONUNBUFFERED` | `1` (logs reach stdout at once) |
| Packages | `rclone`, `poppler-utils` (`pdftoppm`), `ca-certificates`, from Debian |

Labels: `org.opencontainers.image.version` (the release version, `X.Y.Z`) and
`org.opencontainers.image.revision` (the commit SHA). An image built locally without
`--build-arg VERSION=…` reports version `0.0.0+unknown`.
