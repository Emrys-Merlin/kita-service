# CLAUDE.md

kita-service (repo `kita-service`) is a weekly group post helper: once a week it takes a PDF from
pCloud, renders its pages to images, optionally stamps them, and sends one Telegram post (page
album + message + the PDF) to the operator's private chat, who forwards it by hand to a WhatsApp
group and an iCloud shared album. The operator can also send a PDF to the bot with `/ingest`:
kita-service uploads it to pCloud and sends the same post back right away. Read `docs/explanation/decisions.md` (why it works this way, and
why it never posts to WhatsApp or iCloud itself) and `docs/explanation/build-brief.md` (the
original build brief) before starting an issue.

The project is set up like its sibling [odin](https://github.com/Emrys-Merlin/odin); when in
doubt about a convention (layout, release, docs, deployment), do what odin does.

## Workflow

- Work is tracked in GitHub issues (`gh api repos/Emrys-Merlin/kita-service/issues/<n>`;
  milestone **MVP** for the first usable version). One issue per vertical slice; each issue is
  self-contained so a cold Claude Code cloud session can pick it up. Work on exactly one issue per
  session.
- Changes land via PRs that the maintainer reviews; CI must be green.
- Branch from `main`; any branch name is fine (cloud sessions use `claude/<slug>`). Open a PR with
  `Closes #<n>`. Never push to `main`.
- When the work on an issue is done (tests, prek and the docs build green), open the PR yourself
  without asking: this is the maintainer's explicit, standing request. Then watch it for CI and
  review comments.
- Things found outside the issue's scope: note them in the PR description or open a new issue —
  do not fix them in the same PR.
- If an issue's description turns out wrong or incomplete, say so in the PR rather than silently
  deviating.
- Open questions marked in an issue are made configurable, not guessed: ship a sensible default
  in `config.example.toml` and say in the PR which default you chose.

## Release

Every merge to `main` is a release `vX.Y.Z` (git tag, GitHub Release, image on GHCR); the tag is
the only source of the version. The bump comes from the PR's label — set at most one:

| Label | Bump |
|---|---|
| *(none)* | minor (default) |
| `release:major` | major — reserved for going live (`1.0.0`) and breaking changes after that |
| `release:patch` | patch — hotfixes |
| `release:none` | nothing released, no image pushed — docs-only, CI-only, … |

Never create `v*` tags or edit `version` by hand; `.github/workflows/release.yml` does it.

The visibility of the image package on GHCR (private or public) is the maintainer's to handle.
Don't raise it in PRs, issues or summaries, and don't suggest making it public. The docs keep
their generic note on logging in to a private registry.

## Commands

Everything goes through uv; do not use pip or ad-hoc venvs.

- `uv sync` — install
- `uv run pytest` — tests
- `uv run prek run --all-files` — ruff (lint + format) and ty; the same check CI runs
- `uv run --group docs zensical build --strict` — build the docs site; CI runs it too
- `uv run kita-service --help` — the CLI

Add a runtime dependency with `uv add <pkg>` (it updates `uv.lock`; commit both). The container
needs `rclone` and `pdftoppm` (poppler-utils); locally, install them from your distribution to
run the real pipeline — tests never need them.

The prek hook is installed in cloud sessions by `scripts/session-start.sh`.

## Docs

The docs site (`docs/`, nav in `mkdocs.yml`) follows Diátaxis, with the same conventions as odin's
(`docs/how-to/develop/write-docs.md`). CI builds it strictly. Every push to `main` publishes it to
GitHub Pages; the repository variable `DOCS_PUBLISH=false` switches that off
(`docs/how-to/develop/publish-docs.md`).

- Every page is exactly one quadrant: `tutorials/`, `how-to/`, `reference/` or `explanation/`.
  Each page starts with its quadrant line.
- English. German message texts are quoted verbatim. Facts (CLI options, config keys, env vars,
  defaults, placeholders) live once in `reference/`; other pages link there.
- A PR that changes user-visible behaviour updates the matching docs page in the same PR.
- Include repo files instead of copying them (`--8<-- "config.example.toml"`).
- Write for any operator, not for one particular deployment. Name tools from a setup only as examples
  next to the general case. Deployment-specific steps belong in the PR description, not in `docs/`.
  No personal details (names, people, the maintainer's own infrastructure) in `docs/`, issues or
  code.

## Design rules

- The Telegram client (sending and receiving), the clock, the PDF source (rclone: list, fetch,
  upload) and the page renderer (pdftoppm) are interfaces. Tests use fakes and a fixed clock; no
  test may touch the network, the real time, pCloud, rclone or a Telegram bot. (Calling the real `pdftoppm` binary is not allowed in tests
  either; generate tiny PDFs/images in-process if a test needs them.)
- The scheduler is a reconcile loop over (config, state, now) — never "sleep until Monday". Every
  sent message is recorded in the state DB so nothing is sent twice, also after a retry or a
  catch-up run. `--force` is the only way to send again.
- Behaviour lives in the TOML config (`config.example.toml`, where every value shown is the
  default); deployment values and secrets come from env vars (`EnvironmentFile`). Message texts
  are config templates, not code.
- Templates are Jinja2 (`{{ date }}`, `{% if pages > 10 %}…{% endif %}`), rendered in a sandboxed
  environment with `StrictUndefined` and no autoescaping. Every template is parsed when the config
  loads, and a variable outside that template's documented set is a `ConfigError` (use
  `jinja2.meta.find_undeclared_variables`). The variables live in one table in
  `src/kita_service/templates.py`, shared by all templates, and in `docs/reference/templates.md`.
- The bot reads only what it must: it long-polls `getUpdates` (no webhook, no inbound port), acts
  only on messages from `TELEGRAM_CHAT_ID` and ignores everyone else without answering. Every
  handled update is recorded in the state DB, so a restart never handles one twice.
- `--dry-run` runs every step and writes the result to a local folder, but sends nothing and
  records nothing.
- No secrets in the repo: the bot token, chat ID and rclone remote come from env vars; the
  rclone config (with the pCloud OAuth token) lives on the data volume, writable, because rclone
  rewrites it when it refreshes the token.
- Out of scope, permanently: posting to WhatsApp, uploading to iCloud, a general chat bot. The
  bot knows `/ingest`, `/check` and `/version` (and the `/start`/`/help` text that explains them); a new
  command needs its own issue that says why.

## Environment

Cloud sessions have no Telegram, pCloud or secrets. Anything that needs them (creating the bot,
the rclone remote, deployment) is written as a tutorial or how-to in `docs/` for the maintainer to execute.

Pushing changes under `.github/workflows/` needs the `workflow` scope on the session's GitHub
connection. Try the push once. If GitHub refuses it ("without `workflow` scope"), do not retry:

1. Commit the workflow change as its own commit(s), separate from everything else.
2. Export it with `git format-patch` into a `.patch` file and hand that file to the maintainer
   (send it in the session and paste it into the PR description, so it survives the container).
3. Drop those commits from the branch before pushing, and push the rest as usual.
4. Say in the PR that it needs the patch; the maintainer applies it to the PR branch locally with
   `git am`.

Cloud sessions reach GitHub through `gh api` (REST) only; `gh pr` / `gh issue` (GraphQL) do not
work there.
