# Upgrade

**How-to guide** — steps for one task you already know you want to do.

Let auto-update follow new releases, upgrade by hand, and move to a new major version.

!!! note "Assumed setup"

    Commands run as the user that runs kita-service, with files where
    [First deployment](../../tutorials/first-deployment.md) puts them: see
    [Host layout](../../reference/deployment-units.md#host-layout). Adjust the paths if your
    setup differs.

## Turn on automatic updates

```bash
systemctl --user enable --now podman-auto-update.timer
systemctl --user list-timers         # shows podman-auto-update.timer and its next run
podman auto-update --dry-run         # what would be updated now; "false" = up to date
```

The timer runs daily around midnight and updates the container within its major tag (`:0` pulls
every `0.x` release, never `1.0.0`). Which tag the unit follows is listed in
[Deployment units](../../reference/deployment-units.md#image-tags).

An update restarts the container. A weekly check that is interrupted by it is resumed after the
restart: nothing is sent twice.

To see which release is running without a shell on the host, send `/version` to the bot: it
answers with the running version, for example `kita-service 1.4.0`
([`/version`](../../reference/cli.md#version-command)).

## Upgrade right away

Nothing to do for a minor or patch release except waiting for the timer. To take it now:

```bash
podman auto-update
podman exec kita-service kita-service --version      # the running version
```

If the new image does not get healthy, `podman auto-update` puts the previous one back; see
[Roll back](rollback.md).

## Upgrade to a new major version (going live)

A major release (`1.0.0`) is never pulled automatically.

1. Read its release notes on the repo's
   [Releases](https://github.com/Emrys-Merlin/kita-service/releases) page. Apply any config
   change they name ([Change the config](change-config.md)).
2. Change the tag in `~/.config/containers/systemd/kita-service.container`:

    ```ini
    Image=ghcr.io/emrys-merlin/kita-service:1
    ```

    The repo's copy of the unit gets the same change in the going-live PR. If the
    [daily backup](backup.md) is on, change `Image=` in `kita-service-backup.container` the
    same way.

3. Reload and restart:

    ```bash
    systemctl --user daemon-reload
    systemctl --user restart kita-service
    podman exec kita-service kita-service --version
    ```

From now on auto-update follows `1.x`.

## Update the unit files

When a release changes the files in `deploy/quadlet/`:

```bash
git -C ~/kita-service-src pull
cp ~/kita-service-src/deploy/quadlet/kita-service.container \
   ~/kita-service-src/deploy/quadlet/kita-service-data.volume ~/.config/containers/systemd/
systemctl --user daemon-reload
systemctl --user restart kita-service
```

With the [daily backup](backup.md) on, copy its two units as well, as in
[Turn on the daily backup](backup.md#turn-on-the-daily-backup).

This overwrites local edits to the units, e.g. a pinned `Image=` from a [rollback](rollback.md)
or an uncommented `PublishPort=`; make them again afterwards. When a release notes a new
variable, compare the env example with your env file, and when it notes a config change, the
example config with yours:

```bash
diff ~/kita-service-src/deploy/quadlet/kita-service.env.example ~/kita-service/kita-service.env
diff ~/kita-service-src/config.example.toml ~/kita-service/config/config.toml
```

## See also

- [podman-auto-update(1)](https://docs.podman.io/en/latest/markdown/podman-auto-update.1.html)
- [podman-systemd.unit(5)](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html)
  — the Quadlet keys
- [Release](../develop/release.md) — how releases and tags are made
