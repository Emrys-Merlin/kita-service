# Publish the docs site

**How-to guide** — steps for one task you already know you want to do.

CI builds the docs site on every pull request. The `Docs` workflow (`.github/workflows/docs.yml`)
publishes it to GitHub Pages on every push to `main`, unless the repository variable
`DOCS_PUBLISH` is `false`. A Pages site is public, and Pages for a private repository needs a paid
GitHub plan; for a private fork, turn publishing off or check the plan first.

## Turn publishing on

1. In the repository on GitHub, open **Settings → Pages** and set **Source** to
   **GitHub Actions**.
2. If the repository variable `DOCS_PUBLISH` exists with the value `false`, delete it
   (**Settings → Secrets and variables → Actions → Variables**).
3. Open **Actions → Docs → Run workflow** and run it on `main`, so the site goes up now rather than
   with the next merge.

The site appears at `https://<owner>.github.io/<repository>/`, the `site_url` in `mkdocs.yml`.
From then on every push to `main` republishes it.

## Turn publishing off

1. Open **Settings → Secrets and variables → Actions → Variables** and add a repository variable
   `DOCS_PUBLISH` with the value `false`. The `Docs` workflow then skips its jobs.
2. To take down a site that is already up, open **Settings → Pages** and choose
   **Unpublish site**.

The docs source stays in `docs/` either way, and CI keeps building it strictly.
