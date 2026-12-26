#!/usr/bin/env python3
"""Cover fallbacks: performer photo (TPDB/StashDB) and TMDB include_adult. Mocked HTTP only."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import adult_tpdb as T  # noqa: E402
import adult_cover_fallback as F  # noqa: E402
import export_client  # noqa: E402

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-26T12:00:00Z"


class FakeTpdb:
    def __init__(self, performers):
        self.performers = performers
        self.calls = 0
        self.queries = []

    def get(self, path, params):
        self.calls += 1
        q = T.norm(params.get("q"))
        self.queries.append(q)
        return {"data": self.performers.get(q, [])}


class FakeStash:
    def __init__(self, performers):
        self.performers = performers
        self.calls = 0

    def graphql(self, query, variables):
        self.calls += 1
        q = T.norm(variables.get("t"))
        return {"data": {"searchPerformer": self.performers.get(q, [])}}


class FakeTmdb:
    def __init__(self, results):
        self.results = results
        self.calls = 0
        self.queries = []

    def search_movie(self, q, year=""):
        self.calls += 1
        self.queries.append((q, year))
        return {"results": self.results.get(T.norm(q), [])}


def perf(pid, name, image, aliases=()):
    return {"id": pid, "name": name, "aliases": list(aliases), "image": image}


PSTATS = ("performerPending", "performerAsked", "performerMatched", "performerMissed", "performerFailed")
TSTATS = ("tmdbPending", "tmdbAsked", "tmdbMatched", "tmdbMissed", "tmdbFailed")


class Extraction(unittest.TestCase):
    def test_structured_names(self):
        self.assertEqual(F.performer_candidates(
            "(XXX-) Babes - 20120703 - ( Malena Morgan & Hayden Hawkens ) - Young And Perfect - 720p")[:2],
            ["malena morgan", "hayden hawkens"])
        self.assertIn("mia adler", F.performer_candidates("(XXX-) Mia_Adler - Bei bayerischer Hochzeit Quickie mit Trauzeuge"))
        self.assertIn("honey gold", F.performer_candidates("(XXX-) BadDaddyPOV Honey Gold - Messy Girl Gets Punished"))
        self.assertIn("elina holm", F.performer_candidates("(XXX-) Nubiles190310ElinaHolmRedFoxXXX"))
        self.assertIn("anny aurora", F.performer_candidates("(XXX-) AnnyAurora_-_Ich_besuche_Anny_Aurora___POV_Hardcore_Fick_-_Anny_Aurora"))

    def test_stopwords_reject_non_names(self):
        c = F.performer_candidates("(XXX-) La Grigliata Dei Maiali Film Completo Videopornoitaliano Com-570d1d1ab3ee5")
        self.assertNotIn("dei maiali", c)
        self.assertNotIn("videopornoitaliano com", c)
        self.assertFalse(F.ok_name("hochzeit quickie"))
        self.assertFalse(F.ok_name("skinny college"))
        self.assertFalse(F.ok_name("compilation part"))
        self.assertTrue(F.ok_name("malena morgan"))

    def test_known_site_dropped_unless_performer(self):
        raw = "(XXX-) Digital Playground - Something Nice"
        self.assertNotIn("digital playground", F.performer_candidates(raw, set(), {"digital playground"}))

    def test_pure_hash_skipped(self):
        for raw in ["(XXX-) SEX_ART ec084b20ff3c.720", "(XXX-) PIPER_PERRI c0c6a7dd4adf.720", "(XXX-)WEBCAM-GIRL 745985411772"]:
            self.assertEqual(F.junk_category(raw), "junk_site_plus_hash_or_id")
            self.assertFalse(F.eligible(raw, None, False, False))
            self.assertIsNone(F.movie_query(raw))

    def test_named_junk_allowed(self):
        raw = "(XXX-) Babes - 20120703 - ( Malena Morgan & Hayden Hawkens ) - Young And Perfect - 720p"
        self.assertTrue(F.eligible(raw, None, False, False))

    def test_miss_waits_for_scene_fallbacks(self):
        raw = "(XXX-) Ariana Marie The Perfect Applicant Part 2"
        miss = {"status": "miss", "checkedAt": NOW_ISO}
        self.assertTrue(F.eligible(raw, miss, False, False))
        self.assertFalse(F.eligible(raw, miss, True, False))
        miss2 = dict(miss, fallback={"stashdb": {"status": "miss", "checkedAt": NOW_ISO}})
        self.assertTrue(F.eligible(raw, miss2, True, False))
        self.assertFalse(F.eligible(raw, miss2, True, True))
        self.assertFalse(F.eligible(raw, {"status": "match"}, False, False))
        self.assertFalse(F.eligible(raw, None, False, False))  # not asked yet


class MovieFilter(unittest.TestCase):
    def test_movie_like(self):
        self.assertIsNotNone(F.movie_query("(XXX-) Twins Der Einzig Wahre Inzest"))
        self.assertIsNone(F.movie_query("(XXX-) SEX_ART ec084b20ff3c.720"))
        self.assertIsNone(F.movie_query("(XXX-) dpg.24.06.24.nicole.kitt.and.penny.barber.dirty.talk"))

    def test_strict_pick_and_poster(self):
        spec = {"q": "Rocker Braute 2", "year": ""}
        good = {"id": 1, "title": "Rocker Bräute 2", "poster_path": "/abc.jpg"}
        self.assertEqual(F.pick_tmdb(spec, {"results": [good]})["id"], 1)
        self.assertIsNone(F.pick_tmdb(spec, {"results": [dict(good, poster_path=None)]}))
        self.assertIsNone(F.pick_tmdb(spec, {"results": [dict(good, title="Something Else Entirely", original_title="")]}))
        self.assertIsNone(F.pick_tmdb(spec, {"results": [good, dict(good, id=2)]}))
        self.assertEqual(F.tmdb_poster(good), "https://image.tmdb.org/t/p/w500/abc.jpg")

    def test_query_uses_include_adult(self):
        seen = {}

        class Resp:
            def read(self):
                return b'{"results": []}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def opener(req, timeout=0):
            seen["url"] = req.full_url
            return Resp()

        c = F.TmdbClient("abc123", opener=opener, sleep=lambda s: None)
        c.search_movie("Rocker Braute 2")
        self.assertIn("include_adult=true", seen["url"])
        self.assertIn("/search/movie?", seen["url"])


class Passes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, titles, cache_titles):
        (self.dir / "adult-titles.json").write_text(json.dumps({"version": 1, "items": titles}))
        (self.dir / "adult-tpdb.json").write_text(json.dumps({"version": 1, "titles": cache_titles, "performers": {}}))

    def test_performer_match_cache_reuse_and_export(self):
        titles = {
            "premiumtv:movie:1": "(XXX-) Babes - 20120703 - ( Malena Morgan & Hayden Hawkens ) - Young And Perfect - 720p",
            "premiumtv:movie:2": "(XXX-) Twistys - 20110923 - ( Malena Morgan ) - It's All For You - 720p",
            "premiumtv:movie:3": "(XXX-) Fitness Maus - Irgendwas",
            "premiumtv:movie:4": "(XXX-) SEX_ART ec084b20ff3c.720",
            "premiumtv:movie:5": "(XXX-) Scene Match",
        }
        k5 = T.adult_query(titles["premiumtv:movie:5"])["key"]
        ct = {k5: {"status": "match", "source": "scene", "poster": "https://cdn.example.com/a.jpg",
                   "performers": [], "checkedAt": NOW_ISO}}
        k3 = T.adult_query(titles["premiumtv:movie:3"])["key"]
        ct[k3] = {"status": "miss", "checkedAt": NOW_ISO}
        self.write(titles, ct)
        tpdb = FakeTpdb({"malena morgan": [perf(1, "Malena Morgan", "https://thumb.example.com/mm.jpg")]})
        stash = FakeStash({"fitness maus": [{"id": "s1", "name": "FitnessMaus", "aliases": ["Fitness Maus"],
                                             "images": [{"url": "https://stashdb.org/images/fm.jpg"}]}]})
        cache = T.load_cache(self.dir)
        stats = {k: 0 for k in PSTATS}
        F.run_performer_pass(cache, titles, tpdb, stash, NOW, NOW_ISO, False, False, stats)
        T.save_cache(self.dir, cache, NOW_ISO)
        ct = T.load_cache(self.dir)["titles"]
        a = ct[T.adult_query(titles["premiumtv:movie:1"])["key"]]
        b = ct[T.adult_query(titles["premiumtv:movie:2"])["key"]]
        c = ct[T.adult_query(titles["premiumtv:movie:3"])["key"]]
        self.assertEqual(a["status"], "miss")  # scene retries stay possible
        self.assertEqual(a["coverFallback"]["source"], "tpdb-performer")
        self.assertEqual(a["coverFallback"]["poster"], "https://thumb.example.com/mm.jpg")
        self.assertEqual(b["coverFallback"]["poster"], "https://thumb.example.com/mm.jpg")
        self.assertEqual(tpdb.queries.count("malena morgan"), 1)  # asked once, reused
        self.assertEqual(c["coverFallback"]["source"], "stashdb-performer")
        self.assertNotIn(T.adult_query(titles["premiumtv:movie:4"])["key"], ct)
        self.assertEqual(ct[k5]["status"], "match")
        self.assertIn("malena morgan", T.load_cache(self.dir)["performerPhotos"])

        out = export_client.adult_items(self.dir)
        e = out["premiumtv:movie:1"]
        self.assertEqual(set(e), {"adult", "q", "src", "title", "site", "year", "poster", "backdrop", "overview", "performers"})
        self.assertEqual(e["src"], "tpdb-performer")
        self.assertEqual(e["poster"], "https://thumb.example.com/mm.jpg")
        self.assertEqual(e["performers"], [{"name": "Malena Morgan", "photo": "https://thumb.example.com/mm.jpg"}])
        self.assertEqual(out["premiumtv:movie:3"]["src"], "stashdb-performer")
        self.assertEqual(out["premiumtv:movie:5"]["src"], "scene")
        self.assertNotIn("premiumtv:movie:4", out)

    def test_ambiguous_or_inexact_performer_rejected_and_miss_tracked(self):
        titles = {"premiumtv:movie:1": "(XXX-) Mia_Adler - Irgendwas"}
        key = T.adult_query(titles["premiumtv:movie:1"])["key"]
        self.write(titles, {key: {"status": "miss", "checkedAt": NOW_ISO}})
        tpdb = FakeTpdb({"mia adler": [perf(1, "Mia Adler", "https://x.example.com/1.jpg"),
                                       perf(2, "Mia Adler", "https://x.example.com/2.jpg")]})
        stash = FakeStash({"mia adler": [{"id": "z", "name": "Mia Adlerson", "aliases": [],
                                          "images": [{"url": "https://stashdb.org/images/z.jpg"}]}]})
        cache = T.load_cache(self.dir)
        stats = {k: 0 for k in PSTATS}
        F.run_performer_pass(cache, titles, tpdb, stash, NOW, NOW_ISO, False, False, stats)
        rec = cache["titles"][key]
        self.assertFalse(F.has_cover_fallback(rec))
        self.assertEqual(rec["fallback"]["performer"]["status"], "miss")
        self.assertFalse(F._due(rec, "performer", NOW))

    def test_tpdb_miss_recheck_keeps_fallback_cover(self):
        old = {"status": "miss", "checkedAt": NOW_ISO,
               "coverFallback": {"status": "match", "source": "tpdb-performer", "poster": "https://x.example.com/p.jpg"}}
        miss = {"status": "miss", "checkedAt": NOW_ISO}
        T.keep_cover_fallback(old, miss)
        self.assertIn("coverFallback", miss)

    def test_tmdb_pass_stores_and_tracks_miss(self):
        titles = {
            "premiumtv:movie:1": "(XXX-) Rocker Braute 2",
            "premiumtv:movie:2": "(XXX-) Twins Der Einzig Wahre Inzest",
        }
        ct = {T.adult_query(n)["key"]: {"status": "miss", "checkedAt": NOW_ISO} for n in titles.values()}
        self.write(titles, ct)
        tmdb = FakeTmdb({T.norm("Rocker Braute 2"): [
            {"id": 9, "title": "Rocker Braute 2", "poster_path": "/r.jpg", "release_date": "2010-01-01"}]})
        cache = T.load_cache(self.dir)
        stats = {k: 0 for k in TSTATS}
        F.run_tmdb_pass(cache, titles, tmdb, NOW, NOW_ISO, False, False, stats)
        T.save_cache(self.dir, cache, NOW_ISO)
        cache = T.load_cache(self.dir)
        r1 = cache["titles"][T.adult_query(titles["premiumtv:movie:1"])["key"]]
        r2 = cache["titles"][T.adult_query(titles["premiumtv:movie:2"])["key"]]
        self.assertEqual(r1["coverFallback"]["source"], "tmdb-adult")
        self.assertEqual(r1["coverFallback"]["poster"], "https://image.tmdb.org/t/p/w500/r.jpg")
        self.assertEqual(r1["status"], "miss")
        self.assertEqual(r2["fallback"]["tmdbAdult"]["status"], "miss")
        out = export_client.adult_items(self.dir)
        self.assertEqual(out["premiumtv:movie:1"]["src"], "tmdb-adult")
        self.assertEqual(out["premiumtv:movie:1"]["year"], "2010")
        before = tmdb.calls
        stats = {k: 0 for k in TSTATS}
        F.run_tmdb_pass(cache, titles, tmdb, NOW, NOW_ISO, False, False, stats)
        self.assertEqual(tmdb.calls, before)

    def test_missing_keys_skip_gracefully(self):
        titles = {"premiumtv:movie:1": "(XXX-) Rocker Braute 2"}
        key = T.adult_query(titles["premiumtv:movie:1"])["key"]
        self.write(titles, {key: {"status": "miss", "checkedAt": NOW_ISO}})
        cache = T.load_cache(self.dir)
        stats = F.run_fallbacks(self.dir, cache, titles, NOW, NOW_ISO, production=False)
        self.assertEqual(stats["tmdbAsked"], 0)
        self.assertEqual(stats["performerAsked"], 0)
        self.assertNotIn("coverFallback", T.load_cache(self.dir)["titles"][key])

    def test_existing_export_schema_unchanged_for_scene_match(self):
        titles = {"premiumtv:movie:7": "(XXX-) Some Scene"}
        key = T.adult_query(titles["premiumtv:movie:7"])["key"]
        self.write(titles, {key: {"status": "match", "source": "movie", "poster": "https://cdn.example.com/m.jpg",
                                  "background": "", "title": "Some Scene", "site": "Site", "year": "2019",
                                  "overview": "o", "performers": [{"name": "A B", "image": "https://cdn.example.com/p.jpg"}],
                                  "checkedAt": NOW_ISO}})
        e = export_client.adult_items(self.dir)["premiumtv:movie:7"]
        self.assertEqual(e["src"], "movie")
        self.assertEqual(e["performers"], [{"name": "A B", "photo": "https://cdn.example.com/p.jpg"}])


class Workflow(unittest.TestCase):
    def test_adult_job_passes_tmdb_key(self):
        y = (ROOT / ".github/workflows/sync-meta.yml").read_text()
        job = y.split("adult-covers:", 1)[1]
        self.assertIn("TMDB_API_KEY:", job)
        self.assertIn("secrets.TMDB_API_KEY", job)


if __name__ == "__main__":
    unittest.main(verbosity=2)
