---
name: ingest-gpx
description: Ingest a folder of GPX files into this repo's wildlife explorer. Builds an area polygon around all the routes (generous enough to cover the whole region), pulls iNaturalist species for it and refreshes pages/data. Use when the user gives a GPX folder or path, says "ingest", "add these routes", "change the area", or wants to refresh the species data. GPX files are never copied into the repo.
---

# Ingest GPX → area → species

Inputs: a folder of GPX files (searched recursively), plus optional area name, buffer and taxon.
Outputs (both committed, both consumed by `pages/index.html`):

- `pages/data/area.geojson`: one polygon, the boundary only
- `pages/data/species.json`: one entry per species, with its sightings inside the polygon

## Rules

- **Never copy, move or commit GPX files into this repo.** Read them from where they are.
  `.gitignore` blocks `*.gpx` as a backstop. Run `git status` before any commit to check that
  none slipped in.
- Don't write route lines, track points or GPX file names into anything under `pages/`. The
  area polygon is a buffered convex hull, so it doesn't trace the routes. Keep it that way.
- The area is a single region. Re-ingesting replaces the previous area and species data.

## Steps

1. **Inspect the folder.** List every `*.gpx` under it, recursively. Report how many files
   there are. If they look like they span more than one far-apart region (say more than
   ~50 km apart), stop and ask the user which ones to use, because one hull over all of them
   would cover a lot of ground the user doesn't care about.

2. **Pick a name.** Use the name the user gave. Otherwise derive one from the folder or the
   place the routes cover (e.g. "Dolomites"), and tell the user what you picked.

3. **Build the area.**
   ```bash
   make area GPX_DIR="<folder>" NAME="<name>" BUFFER=3
   ```
   `BUFFER` is in km around the convex hull of all points. 3 km suits a cluster of day hikes.
   Use a larger buffer (5–10) for a sparse or tiny cluster, where you want more of the
   surrounding habitat, and a smaller one (1–2) for a long linear route. Check the reported
   km² makes sense.

4. **Fetch species.**
   ```bash
   make fetch            # all taxa, research grade
   make fetch TAXON=birds QUALITY=any   # optional narrowing / widening
   ```
   This makes many API calls with polite pauses: paged observations, taxa in batches of 30,
   then one full Wikipedia article per species for the kid facts. Wikipedia rate-limits with
   long Retry-After waits, so expect several minutes. Run it in the background if needed.

5. **Sanity-check the output.**
   - `species.json` parses and has a non-zero species count. Report the species count,
     sighting count and the top groups.
   - Report how many species got `facts`. Expect fewer than the number with a Wikipedia link,
     because stub articles yield nothing.
   - Don't edit code for the new area. If something only works after an area-specific code
     change, make the code generic instead (see "Stay generic" in `AGENTS.md`).
   - If there are fewer than ~20 species, suggest a larger `BUFFER` or `QUALITY=any`.

6. **Preview** with `make serve` and open http://localhost:8000 if the user wants to look
   before publishing.

7. **Commit** only `pages/data/area.geojson` and `pages/data/species.json`, plus any
   code changes, once the user asks. Pushing to `main` redeploys GitHub Pages.
