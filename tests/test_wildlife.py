import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import wildlife as w
from shapely.geometry import Point, box

GPX = """<?xml version="1.0"?>
<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1">
  <wpt lat="0" lon="0"/>
  <trk><trkseg>
    <trkpt lat="45.52" lon="7.12"/>
    <trkpt lat="45.53" lon="7.13"/>
    <trkpt lat="bad" lon="7.14"/>
  </trkseg></trk>
</gpx>
"""


def obs(id_, taxon_id, lat, lon, date="2024-01-01", obscured=False, name="Foo bar"):
    return {
        "id": id_,
        "geojson": {"coordinates": [lon, lat]},
        "observed_on": date,
        "obscured": obscured,
        "uri": f"https://www.inaturalist.org/observations/{id_}",
        "photos": [{"url": f"https://x/photos/{id_}/square.jpg", "attribution": "(c) someone"}],
        "user": {"login": "someone"},
        "taxon": {"id": taxon_id, "name": name, "preferred_common_name": "foo",
                  "rank": "species", "iconic_taxon_name": "Aves"},
    }


class GpxTest(unittest.TestCase):
    def test_prefers_track_points_and_skips_malformed(self):
        with tempfile.NamedTemporaryFile("w", suffix=".gpx", delete=False) as f:
            f.write(GPX)
        self.assertEqual(w.parse_gpx(f.name), [(45.52, 7.12), (45.53, 7.13)])

    def test_empty_gpx_returns_no_points(self):
        with tempfile.NamedTemporaryFile("w", suffix=".gpx", delete=False) as f:
            f.write('<gpx xmlns="http://www.topografix.com/GPX/1/1"/>')
        self.assertEqual(w.parse_gpx(f.name), [])

    def test_find_gpx_is_recursive_and_case_insensitive(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "sub").mkdir()
            for name in ("a.gpx", "sub/b.GPX", "notes.txt"):
                (Path(d) / name).write_text(GPX)
            self.assertEqual([p.name for p in w.find_gpx(d)], ["a.gpx", "b.GPX"])


class AreaTest(unittest.TestCase):
    def test_utm_epsg(self):
        self.assertEqual(w.utm_epsg(45.5, 7.1), 32632)
        self.assertEqual(w.utm_epsg(-33.9, 151.2), 32756)

    def test_area_covers_points_and_buffer(self):
        pts = [(45.52, 7.12), (45.55, 7.16), (45.50, 7.15)]
        poly, km2 = w.build_area(pts, buffer_km=3)
        for lat, lon in pts:
            self.assertTrue(poly.contains(Point(lon, lat)))
        # ~2.5 km beyond the northernmost point is inside; ~4 km is not
        self.assertTrue(poly.contains(Point(7.16, 45.55 + 2.5 / 111)))
        self.assertFalse(poly.contains(Point(7.16, 45.55 + 4.0 / 111)))
        self.assertGreater(km2, 28)  # at least the bare buffer disc, pi * 3^2

    def test_area_requires_points(self):
        with self.assertRaises(ValueError):
            w.build_area([], 3)

    def test_bbox_area(self):
        poly, km2 = w.bbox_area(-1, 10, 0, 11)
        self.assertEqual(poly.bounds, (10, -1, 11, 0))
        self.assertAlmostEqual(km2, 12309, delta=5)

    def test_bbox_area_rejects_swapped_corners(self):
        with self.assertRaises(ValueError):
            w.bbox_area(0, 10, -1, 11)
        with self.assertRaises(ValueError):
            w.bbox_area(10, 0, 11, -1)

    def test_area_command_writes_bbox_feature(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "area.geojson"
            w.main(["area", "--bbox", "-1", "10", "0", "11", "--name", "Some City", "--out", str(out)])
            props = json.loads(out.read_text())["features"][0]["properties"]
        self.assertEqual(props["name"], "Some City")
        self.assertEqual(props["bbox"], [-1, 10, 0, 11])
        self.assertNotIn("gpx_files", props)


class HelpersTest(unittest.TestCase):
    def test_strip_html(self):
        self.assertEqual(w.strip_html("<b>Birds</b> &amp; <i>more</i>\n  here"), "Birds & more here")
        self.assertEqual(w.strip_html(None), "")

    def test_sized(self):
        self.assertEqual(w.sized("https://x/photos/1/square.jpg", "large"), "https://x/photos/1/large.jpg")
        self.assertEqual(w.sized(None, "large"), "")


class CollectTest(unittest.TestCase):
    def test_clips_to_area_keeps_obscured_and_groups(self):
        area = box(107.0, 10.0, 108.0, 11.0)
        data = [
            obs(1, 10, 10.5, 107.5, date="2023-05-01"),
            obs(2, 10, 10.6, 107.6, date="2024-05-01"),
            obs(3, 20, 12.0, 107.5),                  # outside, precise: dropped
            obs(4, 30, 12.0, 107.5, obscured=True),   # outside but obscured: kept
            {"id": 5, "taxon": {"id": 40}},           # no coords: dropped
        ]
        grouped = w.collect_species(data, area)
        self.assertEqual(sorted(grouped), [10, 30])
        self.assertEqual(len(grouped[10]["observations"]), 2)
        self.assertEqual(grouped[10]["observations"][0]["photo"], "https://x/photos/1/medium.jpg")

    def test_build_species_record(self):
        grouped = w.collect_species(
            [obs(1, 10, 10.5, 107.5, date="2023-05-01"), obs(2, 10, 10.6, 107.6, date="2024-05-01")],
            box(107.0, 10.0, 108.0, 11.0),
        )
        full = {
            "wikipedia_summary": "<b>Foo</b> is a bird.",
            "ancestors": [{"rank": "class", "name": "Aves"}, {"rank": "subclass", "name": "X"}],
            "conservation_statuses": [{"status_name": "vulnerable", "authority": "IUCN Red List",
                                       "place": None, "iucn": 30}],
            "taxon_photos": [{"photo": {"large_url": "https://x/t/large.jpg", "attribution": "a"}}],
            "observations_count": 99,
        }
        rec = w.build_species_record(10, grouped[10], full)
        self.assertEqual(rec["count"], 2)
        self.assertNotIn("observations", rec)
        self.assertEqual(rec["last_seen"], "2024-05-01")
        self.assertEqual(rec["summary"], "Foo is a bird.")
        self.assertEqual([a["rank"] for a in rec["ancestors"]], ["class"])
        self.assertEqual(rec["conservation"][0]["place"], "Global")
        # local photos (newest first) before curated taxon photos
        self.assertEqual([p["url"] for p in rec["photos"]],
                         ["https://x/photos/2/large.jpg", "https://x/photos/1/large.jpg",
                          "https://x/t/large.jpg"])


ARTICLE = """Foo bar, also known as the foo, is a species of toad in the family Bufonidae.
The toad grows to about 20 cm long and eats insects at night.

== Taxonomy ==
It was described in 1799 and eats nothing of interest to kids, honestly, at night.

== Behaviour ==
Tadpoles are black and swim in large groups in streams after the rains.
Short one.
It lays long strings of eggs in ponds and the truncated sentence goes on and on...
"""


class FactsTest(unittest.TestCase):
    def test_kid_facts_prefers_fun_and_skips_taxonomy(self):
        facts = w.kid_facts(ARTICLE)
        self.assertEqual(facts[0], "The toad grows to about 20 cm long and eats insects at night.")
        self.assertIn("Tadpoles are black and swim in large groups in streams after the rains.", facts)
        self.assertFalse(any("described" in f or "also known" in f or f.endswith("...") for f in facts))
        self.assertLessEqual(len(facts), w.MAX_FACTS)

    def test_kid_facts_drops_abbreviation_splits_and_near_duplicates(self):
        text = ("The jackfruit tree is a large evergreen tree that can grow up to 30 m tall. "
                "The jackfruit tree is an evergreen tree that grows up to 30 m tall. "
                "This distinction has led some authors to place O. "
                "Its fruit is the largest tree fruit and can weigh 55 kg.")
        facts = w.kid_facts(text)
        self.assertEqual(len([f for f in facts if "evergreen" in f]), 1)
        self.assertFalse(any(f.endswith(" O.") for f in facts))

    def test_kid_facts_empty(self):
        self.assertEqual(w.kid_facts(""), [])
        self.assertEqual(w.kid_facts(None), [])

    def test_wiki_title(self):
        self.assertEqual(w.wiki_title("https://en.wikipedia.org/wiki/Asian_common_toad"), "Asian common toad")
        self.assertEqual(w.wiki_title("http://en.wikipedia.org/wiki/Kr%C3%A1t"), "Krát")
        self.assertEqual(w.wiki_title("https://de.wikipedia.org/wiki/Kröte"), "")
        self.assertEqual(w.wiki_title(""), "")


if __name__ == "__main__":
    unittest.main()
