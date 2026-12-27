#!/usr/bin/env python3
"""FansDB per-run time cap (FANSDB_BUDGET_MIN, default 5 min).

Run 52026203278: FansDB used the whole shared ~28 min budget, its StopRun escaped
("Unerwarteter Fehler (StopRun)") and the cover fallbacks never ran, because
`python3 scripts/adult_tpdb.py` runs as __main__ while adult_stashdb imports a
second copy of adult_tpdb with its own StopRun class.

This test loads adult_tpdb.py the same way the workflow does (as __main__) and
checks that FansDB stops at its own cap and the fallback step still runs.
Mocked HTTP only.
"""
import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "adult_tpdb.py"
sys.path.insert(0, str(ROOT / "scripts"))

NOW = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)
OLD = "2026-11-20T00:00:00Z"


def load_as_main():
    """Execute adult_tpdb.py as __main__ (without calling main())."""
    src = SCRIPT.read_text(encoding="utf-8").split('if __name__ == "__main__":\n    sys.exit')[0]
    mod = types.ModuleType("__main__")
    mod.__file__ = str(SCRIPT)
    saved = sys.modules.get("__main__")
    saved_adult = sys.modules.pop("adult_tpdb", None)
    sys.modules.pop("adult_stashdb", None)
    sys.modules.pop("adult_cover_fallback", None)
    sys.modules["__main__"] = mod
    try:
        exec(compile(src, str(SCRIPT), "exec"), mod.__dict__)
    finally:
        if saved is not None:
            sys.modules["__main__"] = saved
    import adult_stashdb as S  # noqa: E402
    return mod, S, saved_adult


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)


class SlowEmptyGraphql:
    """Every FansDB search takes `cost` seconds and finds nothing."""

    def __init__(self, clock, cost):
        self.clock, self.cost, self.requests = clock, cost, 0

    def __call__(self, req, timeout=None):
        self.requests += 1
        self.clock.t += self.cost
        body = json.dumps({"data": {"searchScenes": {"scenes": []}}}).encode()

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R(body)


class FakePerfTpdb:
    def __init__(self):
        self.calls = 0

    def get(self, path, params):
        self.calls += 1
        return {"data": []}


class FakeTmdb:
    def __init__(self):
        self.calls = 0

    def search_movie(self, q, year=""):
        self.calls += 1
        return {"results": []}


def miss(fallback=None):
    r = {"status": "miss", "checkedAt": OLD, "clean": 3}
    if fallback:
        r["fallback"] = fallback
    return r


class FansdbTimeCap(unittest.TestCase):
    def setUp(self):
        self.A, self.S, _ = load_as_main()
        self.env = {k: os.environ.pop(k) for k in ("FANSDB_BUDGET_MIN", "FANSDB_API_KEY") if k in os.environ}

    def tearDown(self):
        os.environ.update(self.env)

    def test_script_and_imports_share_one_stoprun(self):
        self.assertIs(self.S.T, self.A)
        self.assertIs(self.S.T.StopRun, self.A.StopRun)

    def _run(self, fans_budget_env=None):
        A, S = self.A, self.S
        if fans_budget_env is not None:
            os.environ["FANSDB_BUDGET_MIN"] = fans_budget_env
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            titles = {}
            cache = {}
            # 40 titles FansDB still has to ask (TPDB + StashDB misses)
            for i in range(1, 41):
                name = f"(XXX-) Studio Number {i} - Very Particular Clip Title Number {i}"
                titles[f"premiumtv:movie:{i}"] = name
                cache[A.adult_query(name)["key"]] = miss({"stashdb": {"status": "miss", "checkedAt": OLD, "clean": 3}})
            # one title all scene sources already missed -> eligible for the cover fallbacks
            done = "(XXX-) Mia_Adler - Bei bayerischer Hochzeit Quickie mit Trauzeuge"
            titles["premiumtv:movie:100"] = done
            done_key = A.adult_query(done)["key"]
            cache[done_key] = miss({"stashdb": {"status": "miss", "checkedAt": OLD, "clean": 3},
                                    "fansdb": {"status": "miss", "checkedAt": OLD, "clean": 3}})
            (d / "adult-titles.json").write_text(json.dumps({"items": titles}))
            (d / "adult-tpdb.json").write_text(json.dumps({"version": 1, "titles": cache, "performers": {}}))

            clock = Clock()
            api = SlowEmptyGraphql(clock, cost=60.0)  # 1 minute per FansDB request
            fans = S.StashdbClient("fans-test-token-not-real", base="https://fans.example.test/graphql",
                                   min_interval=0.0, max_requests=1500, budget_sec=28 * 60,
                                   opener=api, sleep=clock.sleep, clock=clock)
            perf = FakePerfTpdb()
            tmdb = FakeTmdb()
            stats = A.run_step(d, client=None, token="", now=NOW, stashdb_token="", fansdb_client=fans,
                               cover_fallbacks=True, fallback_clients={"perf_tpdb": perf, "tmdb": tmdb})
            out = json.loads((d / "adult-tpdb.json").read_text())
            return stats, api, perf, tmdb, out, done_key, clock

    def test_fansdb_stops_at_five_minutes_and_fallbacks_run(self):
        stats, api, perf, tmdb, out, done_key, clock = self._run()
        self.assertEqual(stats["fansdbStopped"], "budget")
        self.assertFalse(str(stats["stopped"]).startswith("error"), stats["stopped"])
        # ~5 minutes at 1 minute per request, far fewer than the 40 open titles
        self.assertGreater(stats["fansdbAsked"], 0)
        self.assertLessEqual(stats["fansdbAsked"], 6)
        self.assertLess(clock.t - 1000.0, 7 * 60)
        # progress saved
        tried = sum(1 for r in out["titles"].values()
                    if isinstance(r.get("fallback"), dict) and "fansdb" in r["fallback"])
        self.assertGreaterEqual(tried, stats["fansdbAsked"])
        # the cover fallback step ran afterwards
        self.assertIn("coverFallback", stats)
        self.assertGreater(stats["coverFallback"]["performerAsked"] + stats["coverFallback"]["tmdbAsked"], 0)
        self.assertGreater(perf.calls + tmdb.calls, 0)

    def test_budget_is_configurable(self):
        stats, api, perf, tmdb, out, done_key, clock = self._run(fans_budget_env="2")
        self.assertEqual(stats["fansdbStopped"], "budget")
        self.assertLessEqual(stats["fansdbAsked"], 3)
        self.assertIn("coverFallback", stats)

    def test_default_is_five_minutes(self):
        self.assertEqual(self.A.DEFAULT_FANSDB_BUDGET_MIN, 5.0)
        y = (ROOT / ".github" / "workflows" / "sync-meta.yml").read_text()
        self.assertIn('FANSDB_BUDGET_MIN: "5"', y)


if __name__ == "__main__":
    unittest.main(verbosity=2)
