# Weekly Group Post Helper — Build Brief

> Formerly `SPEC.md` at the repo root: the brief the project was bootstrapped from. Kept as
> written, except that personal details are replaced by "the operator" and "the host"; it is not
> published on the docs site (see `exclude_docs` in `mkdocs.yml`). The
> decisions it records are explained for any operator in [Decisions](decisions.md); the work it
> describes is tracked in the GitHub issues of milestone MVP.
>
> Changed by the owner after the brief, in the bootstrap PR (#10): templates are **Jinja2**, not
> odin's `{placeholder}` syntax; and the bot gets one command, **`/ingest`**, which uploads a PDF
> sent to the bot to pCloud and sends the post back (issues #11 and #12). The "Interactive bot
> commands" line under "Out of scope" below is superseded by that.

## Goal

Once a week, a job on the operator's host takes a PDF from pCloud, prepares it, and sends the operator **one Telegram post**. From the phone, the operator then forwards that post by hand:

- to a small WhatsApp group, most of them not technical, and
- to an iCloud **shared album**, one image per PDF page.

The job does not post to WhatsApp or iCloud itself. That was a deliberate choice (see "Decisions").

## Decisions so far

| Topic | Decision | Why |
|---|---|---|
| WhatsApp | The operator forwards by hand; no bot | Unofficial clients (Baileys, whatsmeow, WAHA) break the WhatsApp ToS and risk bans. The official Cloud API Groups feature needs an Official Business Account and allows at most 8 participants. A manual forward takes about 10 seconds a week. |
| iCloud shared album | The operator adds the images from the iOS share sheet | No API can post to shared albums. rclone's iCloud Photos support is read-only. Its trust token also expires after 30 days. |
| Delivery channel | Telegram Bot API, sent to the operator's private chat | Simple and reliable, and the iOS share sheet works from it |
| Source | pCloud through rclone | Already in use |
| Cadence | Weekly | |
| Hosting | Podman on the host, run by a systemd Quadlet `.container` and `.timer` | Podman is preferred. Use `Persistent=true` so a run missed while the host was off gets caught up. One container is enough; there is no need for a pod. |
| Always-on Apple device | Not assumed | That rules out Mac folder actions and Mac-side automation. |

## Pipeline (one run)

1. **Fetch:** `rclone copy` the relevant file(s) from pCloud into a working volume. **The rule for choosing "this week's" file is still open.** Make it a pluggable function, configurable by env (for example a folder per ISO week, the newest file in a folder, or a filename pattern).
2. **Render pages:** `pdftoppm -jpeg -r 150` (poppler), producing one JPEG per page.
3. **Stamp (optional, configurable):** draw a text overlay such as the date or a title on the first page, or on every page, with Pillow. **The exact text and placement are still open.** Use a template string with variables like `{date}` and `{iso_week}`, and allow the stamp to be switched off.
4. **Message text:** render a Jinja2 template from a file, with variables such as date, ISO week and file name.
5. **Send to Telegram:**
   - The requirement is *one post with the attachments*. Telegram limits that:
     - A media group holds **at most 10 items**.
     - **Photos and documents can't be mixed** in one media group.
   - Proposed behaviour:
     - Send the page images with `sendMediaGroup`, with the rendered text as the caption of the first item (caption limit is 1024 characters).
     - If the PDF has more than 10 pages, split it into several albums.
     - Send the original PDF as a separate document message after the album(s). Keep this behind a config flag (`SEND_PDF`, default on). *(Confirmed by the operator.)*
6. **State:** record the source file's hash or ID in a state file on a volume, so the same item is never sent twice, even after a retry or a catch-up run.
7. **Failure handling:** if the source is missing or a step fails, send the operator a short Telegram error message, and log to stdout/journald. Exit non-zero.

## Project setup: copy Emrys-Merlin/odin

**Set this repo up like https://github.com/Emrys-Merlin/odin**, a public sibling project by the same owner, deployed the same way. Clone it and read its `CLAUDE.md`, `pyproject.toml`, `Containerfile`, `.github/workflows/`, `scripts/`, `deploy/` and `docs/` before you start. Reuse its files where they fit, adapted for kita-service. Specifically:

**Versioning and releases**

- Every merge to `main` is a release `vX.Y.Z`. The git tag is the only source of the version (hatchling with `hatch-vcs`, `dynamic = ["version"]`).
- The PR label decides the bump. No label means minor. The other labels are `release:major`, `release:patch` and `release:none`.
- Copy `scripts/release_plan.py` with its tests, and the `release-label.yml` and `release.yml` workflows.
- Nobody creates tags or edits the version by hand.

**Build**

- Use uv for everything: `uv sync`, `uv run pytest`, and a committed `uv.lock`. Never pip.
- Use the same Python version as odin, pinned in `.python-version`.
- Linting: ruff (lint and format) and ty, run through prek, with the same rule set as odin.
- Use the same multi-stage `Containerfile`: uv builder, then a slim runtime with a non-root user, OCI labels, and the `VERSION`/`REVISION` build args.
- The runtime stage additionally needs `rclone` and `poppler-utils`.
- `kita-service --version` must print the version (CI smoke-tests it).

**Artifacts and deployment**

- Image on GHCR at `ghcr.io/emrys-merlin/kita-service`, with tags for the full version, `X.Y`, `X` and `latest`, plus the commit SHA.
- GitHub Release notes with the image digest, like odin's.
- Quadlet units go in `deploy/quadlet/`. Pin the major tag and set `AutoUpdate=registry`, like `odin.container`.
- Use odin's runtime model if it fits: a long-running service with a **reconcile loop over (config, state, now)** instead of "sleep until Monday", every sent action recorded in a state DB, a catch-up grace for missed runs, a health endpoint with `HealthCmd`, and `Notify=healthy`, so that `podman auto-update` can roll back. That replaces the systemd timer proposed above. If you choose the timer instead, explain why in the PR.

**Configuration**

- Behaviour goes in a TOML config: schedule, timezone, message template, stamp settings, `SEND_PDF`, and the file-selection rule. Ship `config.example.toml`, where every value shown is the default.
- Deployment values and secrets come from env vars through an `EnvironmentFile`: Telegram bot token, chat ID, rclone remote and path. Ship `deploy/quadlet/kita-service.env.example`.
- No secrets in the repo.
- rclone refreshes the pCloud OAuth token and **writes it back to `rclone.conf`**, so mount that file read-write (for example on the data volume), not read-only.

**Code design**

- Like odin, the Telegram client and the clock are interfaces.
- Tests use a fake client and a fixed clock. No test touches the network, the real time, pCloud or rclone. Wrap rclone behind an interface too.

**Documentation**

- A Zensical docs site (`mkdocs.yml`) following Diátaxis (tutorials, how-to, reference, explanation), built strictly in CI and published to GitHub Pages by a `docs.yml` workflow, like odin's.
- The minimum:
  - a tutorial for the first deployment: Telegram bot via @BotFather, getting the chat ID, the rclone pCloud remote, the env file, installing the Quadlet units, a first dry run
  - reference pages for configuration, CLI, deployment units and templates
  - an explanation page that records the decisions in this brief, including why there's no WhatsApp or iCloud automation
- Docs are written for any operator. Details of a particular deployment belong in PR descriptions.

**Issues and workflow**

Track work in GitHub issues, as odin does. Read odin's issues (REST: `gh api repos/Emrys-Merlin/odin/issues?state=all`) for tone, structure and level of detail.

- Make one issue per **vertical slice**. Each issue is self-contained, so a cold cloud session can pick it up without this conversation: context, scope, acceptance criteria, which docs pages to touch, and what is out of scope.
- Put the issues for the first usable version on a milestone **MVP**.
- Work on exactly one issue per session.
- Each PR says `Closes #<n>` and gets a `release:*` label if it shouldn't be a minor release.
- Anything outside an issue's scope goes into a new issue or the PR description, never into the same PR.
- If an issue turns out to be wrong, say so in the PR rather than silently deviating.

**Repo hygiene**

- Add a `CLAUDE.md` modelled on odin's: workflow, release, commands, docs and design rules.
- Add `scripts/session-start.sh` and `.claude/settings.json` for cloud sessions.
- Add `.pre-commit-config.yaml`, `.dockerignore`, `.gitignore`, and an MIT `LICENSE`. The holder is the repo owner; copy the name from odin's LICENSE.

## Non-functional requirements

- Libraries: `httpx` (plain Bot API calls; no heavy bot framework), `jinja2` or `string.Template` (pick what odin's templates do, for consistency), `pillow`.
- `--dry-run` mode: run all steps, write the output to a local folder, and send nothing.
- `--force` flag to send again despite the recorded state.
- Default timezone: Europe/Berlin.

## Constraints for cloud agent sessions

- Cloud sessions **can't push changes under `.github/workflows/`**, because the GitHub connection lacks the `workflow` scope. Do what odin's `CLAUDE.md` describes:
  1. Commit the workflow files separately.
  2. Export them with `git format-patch` and paste the patch into the PR description.
  3. Drop those commits before pushing.
- Cloud sessions have no Telegram, pCloud or secrets. Anything that needs them goes into the docs as steps for the owner to carry out.
- Work on a branch (`claude/<slug>`), open a PR against `main`, and never push to `main`.

## Out of scope

- Any automated posting to WhatsApp (no WAHA, Baileys, whatsmeow or Cloud API).
- Any upload to iCloud (Drive or Photos).
- Interactive bot commands. The bot only sends.

## Open questions for the operator (the builder should make these configurable, not guess)

1. The rule for choosing this week's file in pCloud (folder or file naming).
2. The stamp: what text, on which pages, where on the page.
3. The day and time of the weekly run.
4. The message template text.

## First session: what to do

1. Read odin as described above.
2. **Bootstrap PR** (branch `claude/bootstrap`):
   - project skeleton (uv, `pyproject.toml`, `src/kita_service/` with a CLI that has `--version` and `--help`)
   - `Containerfile`
   - lint and test setup
   - `CLAUDE.md`
   - docs skeleton with the explanation page for these decisions
   - this SPEC moved into `docs/explanation/`, or linked from there
   - workflows delivered as a patch, as described above
3. **Write the issues** for the rest of the work as vertical slices on milestone MVP. Roughly:
   1. fetching from pCloud with a configurable file-selection rule
   2. rendering PDF pages
   3. the stamp
   4. the message template
   5. sending to Telegram (albums of at most 10, then the PDF)
   6. state and idempotency
   7. the scheduler/reconcile loop and the health endpoint
   8. Quadlet units and the first-deployment tutorial
   9. error notifications

   Use your judgement on the cuts. Mark the open questions as such inside the issues.
4. Stop there. Implementing the issues happens in later sessions, one issue each.
