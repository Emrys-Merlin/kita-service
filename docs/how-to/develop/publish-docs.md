# Publish the docs site

**How-to guide** — steps for one task you already know you want to do.

CI builds the docs site on every pull request, but publishing it to GitHub Pages is **off** by
default. A Pages site is public even when the repository is private, and Pages for a private
repository needs a paid GitHub plan. The `Docs` workflow (`.github/workflows/docs.yml`) only
deploys when the repository variable `DOCS_PUBLISH` is `true`.

## Turn publishing on

1. In the repository on GitHub, open **Settings → Pages** and set **Source** to
   **GitHub Actions**.
2. Open **Settings → Secrets and variables → Actions → Variables** and add a repository variable
   `DOCS_PUBLISH` with the value `true`.
3. Open **Actions → Docs → Run workflow** and run it on `main`, so the site goes up now rather than
   with the next merge.

The site appears at `https://<owner>.github.io/<repository>/`, the `site_url` in `mkdocs.yml`.
From then on every push to `main` republishes it.

## Turn publishing off

1. Delete the `DOCS_PUBLISH` variable, or set it to anything other than `true`. The `Docs`
   workflow then skips its jobs.
2. To take down a site that is already up, open **Settings → Pages** and choose
   **Unpublish site**.

The docs source stays in `docs/` either way, and CI keeps building it strictly.
