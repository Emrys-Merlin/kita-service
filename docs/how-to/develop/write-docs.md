# Write docs

**How-to guide** — steps for one task you already know you want to do.

How to add or change a page on this site so it fits the rest.

## Build and preview locally

```sh
uv run --group docs zensical serve    # live preview on http://localhost:8000
uv run --group docs zensical build --strict    # what CI runs; warnings fail
```

The site source is `docs/`, its configuration and navigation are in `mkdocs.yml`. A new page
must be added to `nav` there. Publishing the built site is a separate switch:
[Publish the docs site](publish-docs.md).

## Pick the quadrant

The site follows [Diátaxis](https://diataxis.fr). Every page is exactly one of:

| Quadrant | Folder | Answers | Voice |
|---|---|---|---|
| Tutorial | `tutorials/` | "Teach me" — a lesson for a beginner | "We …", one path, every step shows what you should see |
| How-to guide | `how-to/` | "How do I …?" — one task, reader knows the goal | Imperative steps, no background |
| Reference | `reference/` | "What exactly is …?" — facts | Dry, complete, structured like the code |
| Explanation | `explanation/` | "Why …?" — understanding | Prose, may discuss alternatives |

If a page starts doing two jobs, split it and link between the parts. Each page starts with its
quadrant line (copy it from a page in the same folder).

## Rules

- **English**, but German message texts (templates) are quoted verbatim, never translated.
- **Facts live in `reference/` once.** Command syntax, config keys, defaults, placeholders: other
  pages link to the reference instead of repeating them.
- **Behaviour changes update the docs.** A PR that changes something a user or operator notices
  updates the matching page in the same PR.
- **Include, don't copy, repo files.** `--8<-- "config.example.toml"` (pymdownx.snippets, paths
  relative to the repo root) keeps the page in sync with the file. A missing file fails the
  build.
- **Links are relative** (`../reference/cli.md`), so the strict build can check them.
- **Only what is specific to kita-service.** Generic host setup (creating a VM, installing an OS,
  installing podman) is not documented here; pages start from a running machine and link to
  upstream docs where needed.
- **Any operator, not one deployment.** Name tools from a particular setup only as examples next to
  the general case. Setup-specific steps belong in the PR description.

## Diagrams

Mermaid works in fenced code blocks:

````md
```mermaid
flowchart LR
  fetch[Fetch] --> render[Render] --> send[Send]
```
````
