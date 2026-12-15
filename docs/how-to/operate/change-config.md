# Change the config

**How-to guide** — steps for one task you already know you want to do.

Edit the config file or the env file, check it, and restart kita-service.

Every key and variable is listed in [Configuration](../../reference/configuration.md), the
placeholders of the texts in [Templates](../../reference/templates.md).

!!! note "Assumed setup"

    Commands run as the user that runs kita-service, with files where
    [First deployment](../../tutorials/first-deployment.md) puts them: see
    [Host layout](../../reference/deployment-units.md#host-layout). Adjust the paths if your
    setup differs.

## Edit and apply

1. Edit the file:

    ```bash
    nano ~/kita-service/config/config.toml
    ```

2. Check it. The container sees the edited file right away (it is mounted read-only), so this
   checks the new version before kita-service uses it:

    ```bash
    podman exec kita-service kita-service check-config
    ```

    It prints the resolved settings, the next scheduled check and `Config OK: /config/config.toml`
    ([what each line means](../../reference/cli.md#check-config)). An error names the bad key;
    fix it and check again.

3. Restart the service:

    ```bash
    systemctl --user restart kita-service
    journalctl --user -u kita-service -e
    ```

    The log's `starting:` line shows the schedule now in use. If the config is still broken, the
    error shows in the log, and the unit restarts every 10 s until it is fixed.

To see what a changed message text or stamp looks like on a real file, preview it before the next
post:

```bash
podman exec kita-service kita-service once --dry-run --out /data/preview
```

([what it prints](../../reference/cli.md#the-plan-dry-run)). The pages and `message.txt` are in
the volume, under `preview/`; [First deployment](../../tutorials/first-deployment.md#4-look-at-a-dry-run)
shows how to copy them out.

## Change the env file

Edit `~/kita-service/kita-service.env` (the bot token, the chat ID, the remote and folder, the log
level), then:

```bash
systemctl --user restart kita-service
podman exec kita-service kita-service check-config
```

The env file is read when the container starts, so `check-config` shows the new values only after
the restart.

## Take over a new example config

When a release notes a config change, compare the example with yours and copy over what is new:

```bash
git -C ~/kita-service-src pull
diff ~/kita-service-src/config.example.toml ~/kita-service/config/config.toml
```
