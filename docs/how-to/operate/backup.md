# Back up and restore

**How-to guide** — steps for one task you already know you want to do.

Back up kita-service's data volume every day, copy the backups off the machine, and restore
from one.

The data volume `kita-service-data` holds what kita-service cannot rebuild:

- the [state database](../../reference/state-database.md): what was posted, the open questions
  for a note, the Telegram updates already handled. Without it, the next check posts every PDF in
  the folder again (within [`source.max_age_days`](../../reference/configuration.md#file-selection));
- `rclone.conf`, with the pCloud login. Without it, you
  [connect pCloud](../../tutorials/first-deployment.md#2-connect-pcloud) again.

The backup takes both, plus the PDF copies of open questions for a note, into a dated folder on
the host. What exactly it writes: [`kita-service backup`](../../reference/cli.md#backup). The
config folder `~/kita-service/config` and the env file are your own files and not part of it.

!!! note "Assumed setup"

    Commands run as the user that runs kita-service, with files where
    [First deployment](../../tutorials/first-deployment.md) puts them: see
    [Host layout](../../reference/deployment-units.md#host-layout). Adjust the paths if your
    setup differs.

## Turn on the daily backup

1. Install the backup's two units from the clone of the repo: the container next to the other
   Quadlet units, the timer with the plain systemd units (Quadlet does not handle timers):

    ```bash
    git -C ~/kita-service-src pull
    mkdir -p ~/.config/systemd/user
    cp ~/kita-service-src/deploy/quadlet/kita-service-backup.container ~/.config/containers/systemd/
    cp ~/kita-service-src/deploy/quadlet/kita-service-backup.timer ~/.config/systemd/user/
    systemctl --user daemon-reload
    ```

2. Run a backup now, to see that it works:

    ```bash
    systemctl --user start kita-service-backup
    journalctl --user -u kita-service-backup -e
    ls -l ~/kita-service/backups/
    ```

    The command returns when the backup is done. The log ends with

    ```text
    Backed up to /backup/2026-12-15T103000Z: kita-service.db, rclone.conf, work/notes/
    ```

    (`work/notes/` only while a question for a note is open), and `~/kita-service/backups/`
    holds a folder of that name. A `warning:` line about `rclone.conf` means pCloud is not
    connected on this volume.

3. Turn on the timer:

    ```bash
    systemctl --user enable --now kita-service-backup.timer
    systemctl --user list-timers
    ```

    The list contains `kita-service-backup.timer`, next run at 23:30, shortly before the nightly
    auto-update: the newest backup is always one from before an update.

The backup runs next to the service, which keeps running; it mounts the data volume read-only.
It keeps the newest 14 backups and deletes older ones. To keep more or fewer, change `--keep` in
`~/.config/containers/systemd/kita-service-backup.container`, then
`systemctl --user daemon-reload`. All settings of the two units:
[Deployment units](../../reference/deployment-units.md#kita-service-backupcontainer).

To take an extra backup before a risky change, run `systemctl --user start kita-service-backup`
at any time.

## Check on the backups

```bash
systemctl --user list-timers kita-service-backup.timer   # last and next run
systemctl --user status kita-service-backup              # result of the last run
ls -l ~/kita-service/backups/                            # one folder per backup, newest last
```

A failed backup shows as `failed` in `systemctl --user --failed`, with the reason in
`journalctl --user -u kita-service-backup`. It leaves no half-written folder and deletes no old
backup; the next night tries again.

## Copy the backups off the machine

The backups are on the same machine as the volume; a lost disk takes both. Copy
`~/kita-service/backups/` elsewhere regularly with whatever backs up your machines, for example
from another computer:

```bash
rsync -a --delete MACHINE:kita-service/backups/ ~/kita-service-backups/
```

The folders and files belong to the user that runs kita-service and only that user can read
them (mode `700` and `600`): `rclone.conf` holds the pCloud login. Keep every copy as private,
like a password; encrypt it if it leaves machines you control.

## Restore

Restore the newest backup unless you have a reason not to; read
[what an older backup means](#what-an-older-backup-means) first.

1. Pick the backup and note its folder:

    ```bash
    ls ~/kita-service/backups/
    B=~/kita-service/backups/2026-12-15T223000Z
    ```

    If the backup comes from a copy elsewhere, put the folder back on the machine first and
    point `B` at it.

2. Stop the service and the timer, so that nothing writes the volume during the restore:

    ```bash
    systemctl --user stop kita-service-backup.timer kita-service
    ```

3. If the volume is gone (a new machine, a deleted volume), create it:

    ```bash
    podman volume create --ignore kita-service-data
    ```

4. Put the files back with a throwaway container, which gives them the right owner, the image's
   user `kita`:

    ```bash
    podman run --rm --user 0 --network none \
      -v kita-service-data:/data -v "$B":/restore:ro \
      --entrypoint sh ghcr.io/emrys-merlin/kita-service:0 -c \
      'rm -rf /data/work/notes /data/kita-service.db-journal &&
       cp -r /restore/. /data/ && chown -R kita:kita /data'
    ```

    The backup is laid out like the volume, so one `cp` puts every file in its place. The
    container runs as root to read the backup, which belongs to your user on the host; `chown`
    then hands everything to `kita`. It removes the old notes and any leftover journal of the
    old database first, so neither mixes with the restored database. Do not copy the files into
    the volume's directory on the host with `cp`: they would belong to the wrong user inside the
    container.

5. Check the files on the volume:

    ```bash
    podman run --rm -v kita-service-data:/data --entrypoint ls \
      ghcr.io/emrys-merlin/kita-service:0 -l /data
    ```

    `kita-service.db` and `rclone.conf` belong to `kita kita`, `rclone.conf` with
    `-rw-------`.

6. Start the service and the timer again:

    ```bash
    systemctl --user start kita-service kita-service-backup.timer
    ```

    The first command returns once the service is healthy.

7. Check it:

    ```bash
    podman exec kita-service kita-service check-config
    podman exec kita-service kita-service health
    journalctl --user -u kita-service -e
    ```

    `check-config` ends with `Config OK`, `health` prints `up (HTTP 200, version …)`, and the
    log shows no `database schema version` error. The next check (or `/check` in the chat)
    reaches pCloud; if it reports that the login expired, reconnect the remote
    ([Troubleshoot](troubleshoot.md)).

If the service does not start with `database schema version N is newer than supported`, the
backup was made by a newer release than the image you run: run that release or a newer one
([Roll back](rollback.md)).

### What an older backup means

The restored database knows nothing that happened after the backup:

- **Files posted since may be posted again.** A PDF that arrived in the folder after the backup,
  or was sent with `/ingest`, is not in the restored database. The next check finds it as new
  and asks about it (or posts it) again, unless it is older than
  [`source.max_age_days`](../../reference/configuration.md#file-selection) by then. The same
  happens to a PDF whose question for a note was answered after the backup: the restored
  question is open again, so it gets a reminder and is posted after the timeout. To see before
  the start what the next check would post, do a dry run as in
  [First deployment](../../tutorials/first-deployment.md#4-look-at-a-dry-run).
- **Questions asked since are lost.** A question for a note sent after the backup is unknown to
  the restored database: a reply to it does nothing. Its file is asked about again at the next
  check.
- **Messages the bot handled since are not handled again.** Telegram forgets an update once the
  bot has taken it, whatever the database says.
- **An error message may come again** that was already sent after the backup.

A backup from last night costs at most a day of this; a two-week-old one, two weeks.

## Turn the backup off

```bash
systemctl --user disable --now kita-service-backup.timer
rm ~/.config/systemd/user/kita-service-backup.timer
rm ~/.config/containers/systemd/kita-service-backup.container
systemctl --user daemon-reload
```

The backups in `~/kita-service/backups/` stay; delete them when you no longer need them.

## See also

- [`kita-service backup`](../../reference/cli.md#backup) — what a backup holds, and its exit codes
- [Deployment units](../../reference/deployment-units.md#kita-service-backupcontainer) — the
  backup's units
- [State database](../../reference/state-database.md) — what the database records
- [SQLite: online backup API](https://www.sqlite.org/backup.html)
