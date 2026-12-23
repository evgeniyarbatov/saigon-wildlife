# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Cursor, …) working in this repo.

## What this is

A fork-and-go template. GPX files (or a bounding box) → an area polygon → iNaturalist species → a static
species-card site on GitHub Pages. Each fork is one area. Users fork the repo, ingest
their own GPX folder and push the generated data.

## Hard rules

- **Never commit GPX files**, and never copy them into the repo. Read them in place. `.gitignore`
  blocks `*.gpx`. Check `git status` before committing anyway.
- Don't publish anything derived from the tracks except the buffered convex hull. That means no
  route lines, track points, GPX file names or timestamps under `pages/`.
- The site stays **buildless**: one plain `pages/index.html` with no external libraries, reading
  `pages/data/*.json`. Don't add a bundler or framework.
- Every photo shows its `attribution` (iNaturalist photos are CC licensed).

## Stay generic (fork-and-go)

This repo is a template: a fork with a fresh GPX folder must work with no code edits. The
current data is just one example area and must never leak into code.

- Everything area-specific lives **only** in `pages/data/area.geojson` and
  `pages/data/species.json`, which the pipeline regenerates. Code, tests, skills, the Makefile
  and the workflow must not mention the current area: no place names, coordinates, bounding
  boxes, countries, languages, time zones, species, taxon ids or counts taken from it.
- `pages/` must not hardcode an owner, repo or area. The tab title comes from `area.geojson`.
- The site must handle whatever `species.json` holds: any set of groups (unknown iconic taxa
  fall back to "Other"), missing common names, photos, facts or Wikipedia links, and empty
  results. Don't add rules or wording that only make sense for one region's wildlife (e.g.
  per-species warnings, local landmarks, a regional globe emoji).
- `scripts/wildlife.py` must work anywhere on Earth: both hemispheres, any UTM zone, any GPX
  dialect (tracks, routes or waypoints). Don't add defaults tuned to one area.
- Examples in docs and code comments use made-up or clearly generic places, not the current
  area. The README's live-example link is the one allowed exception.
- Before finishing a change, grep the diff for the area name in `area.geojson` and for its
  coordinates. Neither should appear outside `pages/data/`.

## Commands

```bash
make setup                                        # uv sync
make area GPX_DIR=<folder> NAME="<name>" [BUFFER=3]
make area BBOX="<swlat> <swlon> <nelat> <nelon>" NAME="<name>"
make fetch [TAXON=birds] [QUALITY=research]
make run GPX_DIR=... NAME=...                     # area + fetch
make serve                                        # http://localhost:8000
make test                                         # offline unit tests (no network)
make lint / make fmt                              # ruff
```

The `/ingest-gpx` skill (`.claude/skills/ingest-gpx/SKILL.md`) wraps area → fetch → sanity
check. Follow it when a user hands over a GPX folder.

## Architecture

`scripts/wildlife.py` is the whole pipeline. It's a one-shot CLI with two subcommands:

1. `area`
   - `find_gpx` scans the folder recursively.
   - `parse_gpx` takes track points, falling back to route points and then waypoints.
   - `build_area` reprojects to the local UTM zone (`utm_epsg`), takes the convex hull,
     buffers it by `--buffer` km, simplifies it and reprojects back to WGS84.
   - Output: `pages/data/area.geojson`, one Feature whose properties are `name`,
     `area_km2` and `generated`, plus `buffer_km` and `gpx_files`, or `bbox`.
   - `--bbox` skips the GPX steps: `bbox_area` uses the box as the polygon, unbuffered.
2. `fetch`
   - `iter_observations` queries the polygon's bbox, cursor-paginated by `id_above`.
   - `collect_species` clips observations to the polygon with a prepared shapely geometry.
     Obscured records are kept unclipped.
   - Observations are grouped by taxon id.
   - `fetch_taxa` gets full taxon records 30 at a time.
   - `build_species_record` adds photos, with local observation photos first, then curated
     taxon photos, plus ancestors, conservation statuses, the plain-text Wikipedia summary and
     the global count.
   - `add_facts` fetches each full English Wikipedia article. `kid_facts` skips taxonomy and
     reference sections, ranks sentences by `FUN_WORDS` minus `DULL_WORDS` and keeps up to 3 as
     `facts`. It backs off on 429 and honours Retry-After, so keep the pause between articles.
   - Output: `pages/data/species.json`. It holds per-species totals only: the site downloads the
     whole file before the first card, so individual sightings stay out of it.

`pages/index.html`:

- The audience is kids (around 8 years old) exploring with a parent. It's one calm, scrollable
  set of species cards with no header, map, search box or view switching. Keep the wording plain.
- Cards appear in `species.json` order (most sightings first, set by `cmd_fetch`). They form one
  column on phones (≤700px) and an auto-fill grid of ~320px columns on wider screens (page max
  width 1200px).
- Filters at the top: emoji group tiles (`GROUPS`) in an auto-fit grid of equal tiles. They're
  sticky on wide screens and scroll away on phones (≤600px).
- Each card has a full-width photo with its attribution, the name, the emoji group and a
  "seen N times" line, one fact (the first `facts` entry, or else the summary's first
  sentence) and links to Wikipedia and iNaturalist. There are no warning notes.
- Cards render 20 at a time (`PAGE`). More load as the reader nears the "Show more" button,
  or when they tap it. Images use `srcset` across iNat's small/medium/large sizes.
- A hidden `aria-live` line announces the result count. Last seen is shown as relative time ("2 weeks ago").

`.github/workflows/pages.yml` deploys `pages/` on pushes to `main` that touch `pages/**`. The
repo's Pages source must be set to "GitHub Actions".

## Conventions

- Python ≥ 3.11, managed with uv, linted with ruff (line length 110). Tests use `unittest`,
  live in `tests/`, cover only the pure helpers and must not touch the network.
- Be polite to the iNaturalist API: keep the pauses between pages, retry with backoff on
  429/5xx, and keep the descriptive User-Agent without personal contact details.
- Commit generated data as separate `data:` commits from code changes.

## Before you finish a change

- Search for functions, files, settings and dependencies the change left unused, and delete them. Don't comment code out.
- In the same commit, correct whatever the change made wrong in `README.md`, `docs/` and this file. Fix stale lines you come across.
- If the project's purpose or audience changed, rewrite the opening of `README.md` and this file, and propose a new GitHub description.
- Run the tests. The `upkeep` workflow also fails on broken doc links, documented `make` targets that don't exist, and unused Python code.
