#!/usr/bin/env python3
"""recent-covers.json feed for the Manager tab "Neu gefunden" (offline fixtures)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import recent_covers as rc  # noqa: E402


def write(p, obj):
    p.write_text(json.dumps(obj), encoding="utf-8")


class RecentCoversTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        write(self.d / "meta-a.json", {"entries": {
            "movie:1": {"type": "movie", "title": "Film Alt", "posterPath": "/a.jpg", "updatedAt": "2026-12-20T08:00:00Z"},
            "movie:2": {"type": "movie", "title": "Film Neu", "posterPath": "/b.jpg", "updatedAt": "2026-12-27T08:00:00Z"},
            "movie:3": {"type": "movie", "title": "Ohne Cover", "posterPath": "", "updatedAt": "2026-12-27T08:00:00Z"},
            "tv:9": {"type": "tv", "title": "Serie Neu", "posterPath": "/s.jpg", "updatedAt": "2026-12-27T08:00:00Z"},
        }})
        write(self.d / "adult-titles.json", {"items": {
            "premiumtv:movie:10": "(XXX-) Alpha Scene",
            "premiumtv:movie:11": "(XXX-) Beta Scene",
            "one:movie:12": "(XXX-) Beta Scene",
        }})
        write(self.d / "adult-tpdb.json", {"titles": {
            "alpha scene": {"status": "match", "source": "scene", "poster": "https://cdn.theporndb.net/a.jpg", "checkedAt": "2026-12-01T00:00:00Z"},
            "beta scene": {"status": "miss", "checkedAt": "2026-12-01T00:00:00Z", "coverFallback": {
                "status": "match", "source": "tpdb-performer", "poster": "https://thumb.theporndb.net/p.jpg", "checkedAt": "2026-12-27T09:43:36Z"}},
        }})

    def tearDown(self):
        self.tmp.cleanup()

    def feed(self):
        return json.loads((self.d / "recent-covers.json").read_text())

    def test_first_run_uses_real_timestamps_and_maps_sources(self):
        rc.build(self.d, now="2026-12-27T11:00:00Z")
        f = self.feed()
        self.assertEqual(f["version"], 1)
        self.assertEqual(f["counts"], {"all": 5, "movie": 2, "series": 1, "adult": 2})
        by = {(i["type"], i["title"]): i for i in f["items"]}
        self.assertEqual(by[("movie", "Film Neu")]["foundAt"], "2026-12-27T08:00:00Z")
        self.assertEqual(by[("movie", "Film Neu")]["poster"], "https://image.tmdb.org/t/p/w500/b.jpg")
        self.assertEqual(by[("series", "Serie Neu")]["source"], "tmdb")
        adult = by[("adult", "Beta Scene")]
        self.assertEqual(adult["source"], "performer")
        self.assertEqual(adult["foundAt"], "2026-12-27T09:43:36Z")
        self.assertIn(adult["key"], ("premiumtv:movie:11", "one:movie:12"))
        self.assertEqual(by[("adult", "Alpha Scene")]["source"], "tpdb-scene")
        self.assertNotIn("Ohne Cover", [i["title"] for i in f["items"]])
        times = [i["foundAt"] for i in f["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue((self.d / "recent-covers-seen.json").exists())

    def test_second_run_is_stable_and_only_new_covers_are_added(self):
        rc.build(self.d, now="2026-12-27T11:00:00Z")
        before = (self.d / "recent-covers.json").read_bytes()
        rc.build(self.d, now="2026-12-27T12:00:00Z")
        self.assertEqual(before, (self.d / "recent-covers.json").read_bytes())
        meta = json.loads((self.d / "meta-a.json").read_text())
        meta["entries"]["movie:4"] = {"type": "movie", "title": "Film Ganz Neu", "posterPath": "/c.jpg", "updatedAt": "2026-12-27T12:30:00Z"}
        # An old entry refreshed later must not reappear as new.
        write(self.d / "meta-a.json", meta)
        rc.build(self.d, now="2026-12-27T13:00:00Z")
        f = self.feed()
        self.assertEqual(f["items"][0]["title"], "Film Ganz Neu")
        self.assertEqual(f["items"][0]["foundAt"], "2026-12-27T12:30:00Z")
        self.assertEqual(f["updatedAt"], "2026-12-27T13:00:00Z")
        old = [i for i in f["items"] if i["title"] == "Film Alt"][0]
        self.assertEqual(old["foundAt"], "2026-12-20T08:00:00Z")

    def test_caps_keep_adult_visible(self):
        items = []
        for n in range(300):
            items.append({"type": "movie", "key": f"movie:{n}", "foundAt": f"2026-12-27T10:{n % 60:02d}:00Z"})
        for n in range(100):
            items.append({"type": "adult", "key": f"a{n}", "foundAt": "2026-12-01T00:00:00Z"})
        for n in range(50):
            items.append({"type": "series", "key": f"tv:{n}", "foundAt": "2026-12-02T00:00:00Z"})
        chosen = rc.select(items)
        self.assertEqual(len(chosen), 200)
        self.assertEqual(sum(1 for i in chosen if i["type"] == "adult"), 80)
        self.assertEqual(sum(1 for i in chosen if i["type"] == "series"), 40)
        self.assertEqual(sum(1 for i in chosen if i["type"] == "movie"), 80)

    def test_workflows_publish_feed(self):
        sync = (ROOT / ".github/workflows/sync-meta.yml").read_text()
        export = (ROOT / ".github/workflows/export-client.yml").read_text()
        self.assertGreaterEqual(sync.count("data/recent-covers.json"), 2)
        self.assertIn("data/recent-covers-seen.json", sync)
        self.assertIn("data/recent-covers.json", export)
        self.assertIn("recent_covers", (ROOT / "scripts/export_client.py").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=1)
