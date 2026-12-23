#!/usr/bin/env python3
"""
wildlife.py: build an area of interest from GPX files or a bounding box and pull its iNaturalist species.

Two subcommands, run in order:

  area   GPX folder -> pages/data/area.geojson
         Every track/route point from every *.gpx under the folder (recursive) is
         reprojected to local UTM, wrapped in a convex hull and buffered by --buffer km.
         Only the resulting boundary is written: the tracks themselves never leave
         your machine. With --bbox the area is that box instead, unbuffered.

  fetch  area.geojson -> pages/data/species.json
         Queries iNaturalist for the polygon's bounding box (cursor-paginated by id,
         so no 10k cap), clips observations to the polygon, groups them by taxon and
         enriches each taxon with photos, taxonomy, Wikipedia summary and
         conservation status from the taxa endpoint, plus up to 3 kid-friendly facts
         picked from the full Wikipedia article.

Usage:
  python scripts/wildlife.py area ~/Documents/gpx/some-trip --name "Some Trip" --buffer 3
  python scripts/wildlife.py area --bbox SWLAT SWLON NELAT NELON --name "Some City"
  python scripts/wildlife.py fetch [--taxon birds] [--quality research]

Obscured coordinates: iNat randomises the public location of many threatened taxa
(and of observers who opt in) within ~20 km. Those records can't be clipped honestly,
so any that land in the bounding box are kept rather than dropped.
"""

import argparse
import datetime as dt
import html
import json
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
import shapely
from pyproj import Geod, Transformer
from shapely.geometry import MultiPoint, Point, box, mapping, shape
from shapely.prepared import prep

API = "https://api.inaturalist.org/v1"
WIKI_API = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "inaturalist-wildlife (static species explorer; github.com/evgeniyarbatov/inaturalist-wildlife)"
DATA_DIR = Path(__file__).resolve().parent.parent / "pages" / "data"

# Common iNaturalist taxon IDs, for the --taxon convenience flag.
TAXA = {
    "snakes": 85553,      # Serpentes
    "reptiles": 26036,    # Reptilia
    "amphibians": 20978,  # Amphibia
    "birds": 3,           # Aves
    "mammals": 40151,     # Mammalia
    "insects": 47158,     # Insecta
    "plants": 47126,      # Plantae
    "fungi": 47170,       # Fungi
}

# Ancestor ranks shown as the taxonomy breadcrumb on the site.
BREADCRUMB_RANKS = ("kingdom", "phylum", "class", "order", "family", "genus")
MAX_TAXON_PHOTOS = 8
TAXA_BATCH = 30  # iNat accepts up to 30 ids per /taxa request
MAX_FACTS = 3

# Kid-fact scoring: sentences about size, food, venom, night life, records... beat naming trivia.
FUN_WORDS = re.compile(
    r"\b(eats?|feeds?|feeding|diet|prey|hunts?|insects|fruits?|nectar|seeds|grows?|up to|largest|smallest|"
    r"biggest|tiny|giant|cm|mm|metres?|meters?|kg|venom(ous)?|poison(ous)?|toxic|bites?|stings?|night|"
    r"nocturnal|lays?|eggs?|calls?|sings?|songs?|glides?|flies|jumps?|climbs?|swims?|colou?rs?|bright|"
    r"camouflage|hides?|predators?|defen[cs]e|only|rare|endemic|fastest|loud|tadpoles?|babies|young|lives?|forests?|trees?|rivers?|streams?|swamps?|caves?|mountains?|leaves|flowers?|wings?)\b", re.IGNORECASE)
DULL_WORDS = re.compile(
    r"\b(known as|common names?|also called|commonly called|named|synonyms?|binomial|described|genus|"
    r"family|subfamily|classified|taxonomy|taxonomic|phylogenetic|clade|holotype|specimens?|IUCN|"
    r"assessed|subspecies|population trend)\b", re.IGNORECASE)
SKIP_SECTIONS = re.compile(
    r"taxonom|etymolog|systematic|synonym|classification|phylogen|subspecies|references|further reading|"
    r"external links|see also|notes|gallery|bibliography|in culture|literature", re.IGNORECASE)


# ----------------------------------------------------------------------------- GPX


def parse_gpx(path):
    """Return [(lat, lon), ...] from a GPX file, preferring track points over route
    points over waypoints. Namespace-agnostic; malformed points are skipped."""
    root = ET.parse(path).getroot()
    for tag in ("trkpt", "rtept", "wpt"):
        pts = []
        for el in root.iter():
            if el.tag.split("}")[-1] == tag:
                try:
                    pts.append((float(el.attrib["lat"]), float(el.attrib["lon"])))
                except (KeyError, ValueError):
                    continue
        if pts:
            return pts
    return []


def find_gpx(folder):
    """All *.gpx files under folder, recursively, in a stable order."""
    return sorted(p for p in Path(folder).expanduser().rglob("*") if p.suffix.lower() == ".gpx")


# ----------------------------------------------------------------------------- area


def utm_epsg(lat, lon):
    """EPSG code for the UTM zone containing (lat, lon)."""
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def build_area(points, buffer_km, simplify_m=25.0):
    """Convex hull of (lat, lon) points, buffered by buffer_km in real metres.

    Returns (polygon_wgs84, area_km2). The hull rather than per-track buffers keeps
    the boundary generous (it covers the ground between routes) and doesn't trace
    the tracks themselves."""
    if not points:
        raise ValueError("no points to build an area from")
    lat0 = sum(p[0] for p in points) / len(points)
    lon0 = sum(p[1] for p in points) / len(points)
    epsg = utm_epsg(lat0, lon0)
    to_utm = Transformer.from_crs(4326, epsg, always_xy=True).transform
    to_wgs = Transformer.from_crs(epsg, 4326, always_xy=True).transform

    hull = shapely.transform(MultiPoint([(lon, lat) for lat, lon in points]), to_utm, interleaved=False).convex_hull
    area_utm = hull.buffer(buffer_km * 1000.0, quad_segs=16).simplify(simplify_m)
    return shapely.transform(area_utm, to_wgs, interleaved=False), area_utm.area / 1e6


def bbox_area(swlat, swlon, nelat, nelon):
    """(polygon_wgs84, area_km2) for a lat/lon box."""
    if not (-90 <= swlat < nelat <= 90 and -180 <= swlon < nelon <= 180):
        raise ValueError("bbox must be SWLAT SWLON NELAT NELON, south-west corner first")
    poly = box(swlon, swlat, nelon, nelat)
    return poly, abs(Geod(ellps="WGS84").geometry_area_perimeter(poly)[0]) / 1e6


def round_coords(geom, ndigits=5):
    """GeoJSON geometry dict with coordinates rounded (~1 m at 5 dp)."""
    def rnd(c):
        if isinstance(c[0], (int, float)):
            return [round(v, ndigits) for v in c]
        return [rnd(x) for x in c]
    g = mapping(geom)
    return {"type": g["type"], "coordinates": rnd(g["coordinates"])}


def gpx_area(args):
    """(polygon_wgs84, area_km2, source properties) from the GPX folder."""
    files = find_gpx(args.gpx_dir)
    if not files:
        sys.exit(f"No .gpx files under {args.gpx_dir}")
    points = []
    for f in files:
        pts = parse_gpx(f)
        print(f"  {len(pts):>6} points  {f.name}", file=sys.stderr)
        points.extend(pts)
    if not points:
        sys.exit("GPX files contained no points")

    poly, area_km2 = build_area(points, args.buffer)
    return poly, area_km2, {"buffer_km": args.buffer, "gpx_files": len(files)}


def cmd_area(args):
    if args.bbox:
        poly, area_km2 = bbox_area(*args.bbox)
        source = {"bbox": args.bbox}
    else:
        poly, area_km2, source = gpx_area(args)
    feature = {
        "type": "Feature",
        "properties": {
            "name": args.name,
            **source,
            "area_km2": round(area_km2, 1),
            "generated": dt.datetime.now().astimezone().date().isoformat(),
        },
        "geometry": round_coords(poly),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}, indent=1) + "\n")
    print(f"Area '{args.name}': {area_km2:.1f} km² -> {out}")


# ----------------------------------------------------------------------------- iNat


def api_get(session, path, params=None, attempts=5):
    """GET an iNat endpoint with retry on dropped connections and 429/5xx."""
    delay = 2.0
    for attempt in range(attempts):
        try:
            r = session.get(f"{API}/{path}", params=params, timeout=60)
            r.raise_for_status()
            return r.json()
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt + 1 == attempts:
                raise
            print(f"  {exc.__class__.__name__}; retrying in {delay:.0f}s", file=sys.stderr)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status not in (429, 500, 502, 503, 504) or attempt + 1 == attempts:
                raise
            print(f"  HTTP {status}; retrying in {delay:.0f}s", file=sys.stderr)
        time.sleep(delay)
        delay *= 2


def iter_observations(session, bbox, taxon_id=None, quality_grade="research",
                      per_page=200, pause=0.7):
    """Yield observation dicts inside bbox (minx, miny, maxx, maxy), cursor-paginated by id."""
    minx, miny, maxx, maxy = bbox
    params = {
        "swlat": miny, "swlng": minx, "nelat": maxy, "nelng": maxx,
        "geo": "true", "captive": "false",
        "per_page": per_page, "order_by": "id", "order": "asc",
    }
    if quality_grade:
        params["quality_grade"] = quality_grade
    if taxon_id:
        params["taxon_id"] = taxon_id
    id_above, fetched = 0, 0
    while True:
        params["id_above"] = id_above
        results = api_get(session, "observations", params).get("results", [])
        if not results:
            break
        yield from results
        fetched += len(results)
        id_above = max(o["id"] for o in results)
        print(f"  fetched {fetched} observations", file=sys.stderr)
        if len(results) < per_page:
            break
        time.sleep(pause)


def obs_coords(obs):
    """(lat, lon) or None from an observation record."""
    geo = obs.get("geojson")
    if geo and geo.get("coordinates"):
        lon, lat = geo["coordinates"]
        return lat, lon
    loc = obs.get("location")
    if loc:
        try:
            lat, lon = map(float, loc.split(","))
            return lat, lon
        except ValueError:
            pass
    return None


def is_obscured(obs):
    return bool(obs.get("obscured") or obs.get("taxon_geoprivacy") in ("obscured", "private"))


def strip_html(s):
    """Plain text from iNat's HTML snippets (Wikipedia summaries carry <b>, <i>, links)."""
    text = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def sized(url, size):
    """iNat photo URL at another size (square/small/medium/large/original)."""
    return re.sub(r"/(square|small|medium|large|original|thumb)\.", f"/{size}.", url or "")


def slim_observation(obs):
    photos = obs.get("photos") or []
    p = photos[0] if photos else {}
    return {
        "date": obs.get("observed_on") or "",
        "photo": sized(p.get("url"), "medium") if p else "",
        "attribution": p.get("attribution", ""),
    }


def collect_species(observations, area):
    """Clip observations to the area polygon and group them by taxon id.

    Returns {taxon_id: {"taxon": <obs taxon dict>, "observations": [...]}}."""
    inside = prep(area)
    species = {}
    for obs in observations:
        taxon = obs.get("taxon") or {}
        c = obs_coords(obs)
        if not taxon.get("id") or not c:
            continue
        lat, lon = c
        if not is_obscured(obs) and not inside.contains(Point(lon, lat)):
            continue
        entry = species.setdefault(taxon["id"], {"taxon": taxon, "observations": []})
        entry["observations"].append(slim_observation(obs))
    return species


def fetch_taxa(session, ids, pause=0.7):
    """Full taxon records for ids, batched, keyed by id."""
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), TAXA_BATCH):
        batch = ids[i:i + TAXA_BATCH]
        for t in api_get(session, "taxa/" + ",".join(map(str, batch))).get("results", []):
            out[t["id"]] = t
        print(f"  taxon details {min(i + TAXA_BATCH, len(ids))}/{len(ids)}", file=sys.stderr)
        time.sleep(pause)
    return out


def taxon_photos(full, observations):
    """Up to MAX_TAXON_PHOTOS photos: local observation photos first (this area),
    then the taxon's curated photos."""
    photos, seen = [], set()
    for o in sorted(observations, key=lambda o: o["date"], reverse=True):
        if o["photo"] and o["photo"] not in seen:
            seen.add(o["photo"])
            photos.append({"url": sized(o["photo"], "large"), "attribution": o["attribution"],
                           "local": True})
        if len(photos) >= MAX_TAXON_PHOTOS // 2:
            break
    for tp in (full or {}).get("taxon_photos") or []:
        p = tp.get("photo") or {}
        url = p.get("large_url") or sized(p.get("url"), "large")
        if url and url not in seen:
            seen.add(url)
            photos.append({"url": url, "attribution": p.get("attribution", ""), "local": False})
        if len(photos) >= MAX_TAXON_PHOTOS:
            break
    return photos


def build_species_record(taxon_id, entry, full):
    taxon, obs = entry["taxon"], entry["observations"]
    full = full or {}
    ancestors = [
        {"rank": a["rank"], "name": a["name"], "common": a.get("preferred_common_name", "")}
        for a in full.get("ancestors") or [] if a.get("rank") in BREADCRUMB_RANKS
    ]
    statuses = [
        {
            "status": s.get("status_name") or s.get("status", ""),
            "authority": s.get("authority", ""),
            "place": (s.get("place") or {}).get("display_name", "") if s.get("place") else "Global",
            "iucn": s.get("iucn"),
        }
        for s in full.get("conservation_statuses") or []
    ]
    obs_sorted = sorted(obs, key=lambda o: o["date"], reverse=True)
    return {
        "id": taxon_id,
        "name": taxon.get("name", ""),
        "common": (taxon.get("preferred_common_name") or full.get("preferred_common_name") or ""),
        "rank": taxon.get("rank", ""),
        "group": taxon.get("iconic_taxon_name") or "Other",
        "photos": taxon_photos(full, obs_sorted),
        "ancestors": ancestors,
        "conservation": statuses,
        "extinct": bool(full.get("extinct")),
        "summary": strip_html(full.get("wikipedia_summary")),
        "wikipedia": full.get("wikipedia_url") or "",
        "global_count": full.get("observations_count", 0),
        "taxon_url": f"https://www.inaturalist.org/taxa/{taxon_id}",
        "count": len(obs),
        "last_seen": obs_sorted[0]["date"] if obs_sorted else "",
    }


def wiki_title(url):
    """Article title from a Wikipedia URL, or '' if it isn't one."""
    m = re.match(r"https?://(\w+)\.(?:m\.)?wikipedia\.org/wiki/([^#?]+)", url or "")
    return urllib.parse.unquote(m.group(2)).replace("_", " ") if m and m.group(1) == "en" else ""


def fetch_wiki_text(session, title, attempts=5):
    """Plain-text extract of a whole English Wikipedia article ('' if it can't be had).

    Wikimedia rate-limits bursts with 429: back off (honouring Retry-After) and retry."""
    params = {"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
              "format": "json", "titles": title}
    delay = 5.0
    for attempt in range(attempts):
        try:
            r = session.get(WIKI_API, params=params, timeout=30)
            if r.status_code == 429 or r.status_code >= 500:
                wait = float(r.headers.get("Retry-After") or delay)
                print(f"  Wikipedia HTTP {r.status_code}; retrying in {wait:.0f}s", file=sys.stderr)
                time.sleep(wait)
                delay *= 2
                continue
            r.raise_for_status()
            pages = r.json().get("query", {}).get("pages", {})
            return next(iter(pages.values()), {}).get("extract", "") or ""
        except (requests.RequestException, ValueError) as exc:
            if attempt + 1 == attempts:
                print(f"  Wikipedia {title!r}: {exc}", file=sys.stderr)
                return ""
            time.sleep(delay)
    return ""


def kid_facts(text, limit=MAX_FACTS):
    """Pick up to `limit` short, kid-friendly sentences from an article's plain text.

    Skips taxonomy/etymology/reference sections, very short or long sentences, and anything
    truncated or citation-heavy; ranks the rest by FUN_WORDS minus DULL_WORDS."""
    scored, section = [], ""
    for block in re.split(r"\n+", text or ""):
        head = re.fullmatch(r"\s*=+\s*(.*?)\s*=+\s*", block)
        if head:
            section = head.group(1)
            continue
        if SKIP_SECTIONS.search(section):
            continue
        for sent in re.findall(r"[^.!?]+[.!?]+(?=\s|$)", block):
            sent = sent.strip()
            if (not 30 <= len(sent) <= 220 or sent.endswith("...") or sent.count("(") > 1
                    or ":" in sent or not sent[0].isupper()
                    or re.search(r"\b[A-Z]\.$", sent)):  # split at an abbreviation ("O. coarctata")
                continue
            score = 2 * len(FUN_WORDS.findall(sent)) - 3 * len(DULL_WORDS.findall(sent))
            if score >= 0:  # neutral sentences are a fallback for stub articles
                scored.append((score, len(scored), sent))
    scored.sort(key=lambda t: (-t[0], t[1]))
    facts = []
    for _, _, sent in scored:
        if not any(similar(sent, f) for f in facts):
            facts.append(sent)
        if len(facts) == limit:
            break
    return facts


def similar(a, b, threshold=0.6):
    """True when two sentences share most of their words (Jaccard), e.g. a lead and a
    Description sentence that say the same thing."""
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= threshold


def add_facts(session, species, pause=1.0):
    """Attach `facts` to each species record from its full Wikipedia article, falling back to
    the iNat summary."""
    for i, sp in enumerate(species, 1):
        title = wiki_title(sp["wikipedia"])
        text = fetch_wiki_text(session, title) if title else ""
        sp["facts"] = kid_facts(text) or kid_facts(sp["summary"])
        if i % 25 == 0 or i == len(species):
            print(f"  facts {i}/{len(species)}", file=sys.stderr)
        if title:
            time.sleep(pause)


def cmd_fetch(args):
    fc = json.loads(Path(args.area).read_text())
    feature = fc["features"][0]
    area = shape(feature["geometry"])
    taxon_id = TAXA.get(args.taxon)
    quality = None if args.quality == "any" else args.quality
    print(f"Area '{feature['properties'].get('name')}', bbox {area.bounds}", file=sys.stderr)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    grouped = collect_species(
        iter_observations(session, area.bounds, taxon_id=taxon_id, quality_grade=quality), area
    )
    print(f"{sum(len(e['observations']) for e in grouped.values())} observations "
          f"of {len(grouped)} taxa inside the area", file=sys.stderr)

    full = fetch_taxa(session, grouped)
    species = [build_species_record(tid, e, full.get(tid)) for tid, e in grouped.items()]
    species.sort(key=lambda s: (-s["count"], s["common"] or s["name"]))
    add_facts(session, species)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated": dt.datetime.now().astimezone().date().isoformat(),
        "quality": args.quality,
        "taxon": args.taxon or "all",
        "species": species,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"Wrote {len(species)} species -> {out}")


# ----------------------------------------------------------------------------- main


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("area", help="build the area polygon from a folder of GPX files or a bounding box")
    src = a.add_mutually_exclusive_group(required=True)
    src.add_argument("gpx_dir", nargs="?", help="folder searched recursively for *.gpx")
    src.add_argument("--bbox", nargs=4, type=float, metavar=("SWLAT", "SWLON", "NELAT", "NELON"),
                     help="use this lat/lon box as the area instead of GPX files")
    a.add_argument("--name", required=True, help="display name for the area")
    a.add_argument("--buffer", type=float, default=3.0, help="buffer around the GPX hull, km (default 3)")
    a.add_argument("--out", default=str(DATA_DIR / "area.geojson"))
    a.set_defaults(func=cmd_area)

    f = sub.add_parser("fetch", help="pull iNaturalist species for the area polygon")
    f.add_argument("--area", default=str(DATA_DIR / "area.geojson"))
    f.add_argument("--taxon", choices=sorted(TAXA), help="restrict to a taxonomic group")
    f.add_argument("--quality", default="research", choices=["research", "needs_id", "casual", "any"])
    f.add_argument("--out", default=str(DATA_DIR / "species.json"))
    f.set_defaults(func=cmd_fetch)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
