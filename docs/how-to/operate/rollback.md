# Roll back

**How-to guide** — steps for one task you already know you want to do.

Go back to an earlier image.

!!! note "Assumed setup"

    Commands run as the user that runs kita-service, with files where
    [First deployment](../../tutorials/first-deployment.md) puts them: see
    [Host layout](../../reference/deployment-units.md#host-layout). Adjust the paths if your
    setup differs.

## A new image does not start

Nothing to do: when the unit fails to start after an update, `podman auto-update` puts the
previous image back by itself. "Started" means healthy (`Notify=healthy`): an image whose service
runs but never gets healthy within 15 minutes — say, it cannot read its config or never finishes
a tick — is rolled back too. Check that it did:

```bash
journalctl --user -u podman-auto-update
podman exec kita-service kita-service --version
```

A failing weekly check (pCloud or Telegram unreachable) does not make the service unhealthy, so
it does not cause a rollback; it sends an [error message](troubleshoot.md) instead.

## A release starts but misbehaves

Pin the last good version. Exact version tags never move, so auto-update leaves a pinned unit
alone.

1. Find the last good version on the repo's
   [Releases](https://github.com/Emrys-Merlin/kita-service/releases) page. Read the release notes
   of the versions you skip back over: an older version may not read a database changed by a
   newer one (see [Schema version](../../reference/state-database.md#schema-version)).
2. Set it in `~/.config/containers/systemd/kita-service.container`:

    ```ini
    Image=ghcr.io/emrys-merlin/kita-service:0.4.0
    ```

3. Reload and restart:

    ```bash
    systemctl --user daemon-reload && systemctl --user restart kita-service
    podman exec kita-service kita-service --version
    ```

Once a fixed release is out, set `Image=` back to the major tag
(`ghcr.io/emrys-merlin/kita-service:0`) the same way, so auto-update follows releases again.

## The old version does not read the database

If the pinned version stops with `database schema version N is newer than supported`, the newer
version has changed the state database. Go back to a version that reads it (the newest one before
the misbehaving release that has the same schema), or to the major tag and wait for a fix. Do not
delete the database to get around it: it records what was posted, and without it the next check
posts every PDF in the folder again (within `source.max_age_days`).

If you must run the older version all the same, and the [daily backup](backup.md) is on,
[restore](backup.md#restore) the newest backup from before the update: it has the old schema.
Read [what an older backup means](backup.md#what-an-older-backup-means) first.
