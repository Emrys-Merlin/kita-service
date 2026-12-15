# Health endpoint

**Reference** — exact facts to look up.

While [`kita-service run`](cli.md#run) runs, it answers `GET /health` on
[`KITA_HEALTH_PORT`](configuration.md#environment-variables) (default `8081`, on all interfaces;
`0` turns it off). [`kita-service health`](cli.md#health) asks it from the same host; a
container health check and `podman auto-update`'s rollback rely on it.

Answering never calls Telegram, rclone or the state database, so polling it costs nothing and
cannot fail on their account.

## Request

| Request | Answer |
|---|---|
| `GET /health` (any query string) | `200` when the service is up, `503` when it is down; the JSON below. |
| another method on `/health` | `405`, with `Allow: GET`. |
| another path | `404`. |
| not an HTTP request | `400`. |

Every answer is JSON (`Content-Type: application/json`) and closes the connection. A request that
is not complete within 5 seconds is dropped.

## Body

```json
{
  "status": "up",
  "version": "1.2.3",
  "last_tick": "2026-12-13T17:01:00+00:00",
  "last_check": {
    "week": "2026-W50",
    "outcome": "completed",
    "at": "2026-12-13T17:00:04+00:00",
    "posted": 2,
    "step": null
  },
  "last_poll": "2026-12-13T17:01:30+00:00",
  "reasons": [],
  "warnings": []
}
```

| Field | Meaning |
|---|---|
| `status` | `up` or `down`. |
| `version` | The running version (`X.Y.Z` for a release). |
| `last_tick` | When the last tick of the loop finished without an error (UTC, ISO 8601); `null` before the first one. |
| `last_check` | The last weekly check this process ran or reported, `null` if none yet (it is not read from the state database, so it starts empty after a restart). |
| `last_check.week` | The ISO week of the check's [slot](configuration.md#schedule). |
| `last_check.outcome` | `completed`, `failed` (it is retried) or `missed` (its catch-up window ended). |
| `last_check.at` | When it ended (UTC). |
| `last_check.posted` | Files the completed check posted; `null` otherwise. |
| `last_check.step` | The [step](../how-to/operate/troubleshoot.md#error-messages-by-step) a failed check failed in; `null` otherwise. |
| `last_poll` | When the bot's last request for new messages (`getUpdates`) succeeded (UTC); `null` before the first one, and while the [bot](configuration.md#bot) is off. |
| `reasons` | Why the service is down; empty when it is up. |
| `warnings` | Things the operator may want to look at, which do not make it down. |

The body holds no file names, error texts or chat data: the port may be reachable by more people
than the chat.

## Down

The service is `down` while one of these holds, with the reason in `reasons`:

| Reason | When |
|---|---|
| `starting` | The loop has not started yet; or no tick has finished yet, none is in progress, and the start is at most 3 × [`schedule.tick`](configuration.md#schedule) ago. |
| `no tick finished since the start N min ago` | The same, but the start is longer ago: every tick so far failed. |
| `last tick finished N min ago` | The last tick that finished without an error is more than 3 × `schedule.tick` ago, and no tick is in progress. |
| `no successful Telegram poll since the start N min ago` | The [bot](configuration.md#bot) is on, none of its requests for new messages has succeeded yet, and the start is more than 3 × [`bot.poll_timeout`](configuration.md#bot) (at least 1 minute) ago. |
| `last successful Telegram poll N min ago` | The same, for the last successful request. |

A tick in progress — a check that renders and sends several files — counts as alive for up to
30 minutes (or 3 ticks, if that is longer), so a long check does not make the service down. The
same holds for the bot while it handles a command (an `/ingest` or a `/check`, which may also
wait for a weekly check to finish). A
tick fails when one of its jobs raises an unexpected error (the state database is locked, for
example); a failed weekly check is not one of those, it is handled and reported.

## Warnings

A failed or missed weekly check is a warning, not a reason to be down: a passing rclone or
Telegram problem must not make `podman auto-update` roll back a working image. A bot that cannot
poll Telegram for minutes is a reason (a broken bot token makes every poll fail, and an image
that cannot read the chat should be rolled back); a failed `/ingest` or `/check` is neither, it is answered
in the chat. The operator gets
an [error message](configuration.md#errors) in the chat for it anyway.

| Warning | When |
|---|---|
| `weekly check for WEEK failed in step STEP; retrying` | The last check failed; it is retried after [`schedule.retry_interval`](configuration.md#schedule). |
| `weekly check for WEEK missed: its catch-up window ended` | The window ended without a completed check. |
| `polling Telegram fails since N min ago; retrying` | The bot's last requests for new messages failed, not yet long enough to be down. A successful one clears it. |

A later completed check clears the warning.
