#!/usr/bin/env python3
"""Adult covers from ThePornDB (TPDB) for titles the sync marks as adult.

Input   data/adult-titles.json   written by sync_meta.py (adult groups only,
                                 same detection as the TMDB exclusion:
                                 title.looks_adult / sync_meta.is_adult_group)
Cache   data/adult-tpdb.json     matches + misses + performer lookups, so a
                                 title is not asked again every night
Output  (via export_client.py)   data/client-v1/adult-*.json, map "adult"

Rules
- Secret only from env TPDB_API_KEY (GitHub secret). Never logged, never written.
- After ThePornDB misses, a StashDB fallback uses STASHDB_API_KEY the same way
  (optional: if the secret is missing the fallback is skipped and the job stays green).
- ~1 request/second (TPDB_MIN_INTERVAL_SEC), at most TPDB_MAX_REQUESTS per run,
  at most TPDB_BUDGET_MIN minutes, shared: ThePornDB pending first, leftover for StashDB.
  Unfinished titles simply wait for the next night.
- Only confident matches (title similarity, site check, year check, no ties).
- Performer image via /performers?q= only when exactly one performer has that name.
- Never fails the workflow: every error is logged (without titles or the key)
  and the script exits 0. Logs contain counts only (the Actions log is public).
  Unexpected errors (e.g. IncompleteRead) still write the cache for work already done.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from title import clean  # noqa: E402
import adult_names as N  # noqa: E402

# `python3 scripts/adult_tpdb.py` loads this file as __main__. Without this alias,
# `import adult_tpdb` inside adult_stashdb.py / adult_cover_fallback.py would load a
# second copy of this module, and the StopRun they raise would not be caught by
# `except StopRun` here (run 52026203278: FansDB budget stop escaped as
# "Unerwarteter Fehler (StopRun)" and skipped the cover fallbacks).
if __name__ == "__main__":
    sys.modules.setdefault("adult_tpdb", sys.modules["__main__"])

CLEAN_VERSION = N.CLEAN_VERSION

API_BASE = "https://api.theporndb.net"
TITLES_FILE = "adult-titles.json"
CACHE_FILE = "adult-tpdb.json"
CACHE_VERSION = 1
MATCH_REFRESH_DAYS = 180
MISS_RETRY_DAYS = 30
PERFORMER_RETRY_DAYS = 60
DEFAULT_MIN_INTERVAL = 1.0
DEFAULT_MAX_REQUESTS = 1500
DEFAULT_BUDGET_MIN = 28.0
# FansDB gets at most this many minutes per run (FANSDB_BUDGET_MIN), and never more
# than what is left of the shared TPDB_BUDGET_MIN. When it is spent, FansDB stops
# cleanly and the cover fallbacks (performer photo, TMDB adult) still run.
DEFAULT_FANSDB_BUDGET_MIN = 5.0
THRESHOLD = 0.9
TIE_DELTA = 0.02
PERFORMERS_MAX = 6
OVERVIEW_MAX = 600
HTTP_TIMEOUT = 20
USER_AGENT = "premiumtv-meta/1.0 (+https://github.com/Pizzamaster2026/premiumtv-meta)"

_ADULT_PREFIX = re.compile(r"^\s*\(\s*XXX\s*-?\s*\)\s*", re.I)
_DATED = re.compile(r"^([A-Za-z0-9]{3,40})[ .](\d{2})[ .](\d{2})[ .](\d{2})[ .](.+)$")
_JUNK_TOKEN = re.compile(r"(?=[a-z]*\d)(?=\d*[a-z])[0-9a-f]{10,}|\d{9,}|[a-z]*\d{6,}[a-z0-9]*")
_URL = re.compile(r"https://[A-Za-z0-9.-]+/[^\s\"'<>]{1,480}")


def log(msg: str) -> None:
    print(f"[TPDB] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def norm(s: Any) -> str:
    """Same normalisation as export_client.norm (player key logic)."""
    s = str(s or "").lower().replace("ß", "ss")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def compact(s: Any) -> str:
    return norm(s).replace(" ", "")


def adult_query(name: Any) -> dict:
    """Strip the (XXX-) catalogue marker, then the normal title cleaning."""
    s = _ADULT_PREFIX.sub("", str(name or ""), count=1)
    c = clean(s, "")
    q = c["q"].strip()
    site, part = "", q
    m = re.match(r"^(.{2,80}?)\s+[-–]\s+(.{2,})$", q)
    if m:
        site, part = m.group(1).strip(), m.group(2).strip()
    out = {"q": q, "key": norm(q), "year": c["year"], "left": site, "right": part, "date": ""}
    # Release-name style: "site.yy.mm.dd.performer.names" (TPDB's parser knows it).
    m = _DATED.match(q)
    if m:
        out["left"] = m.group(1)
        out["date"] = f"20{m.group(2)}-{m.group(3)}-{m.group(4)}"
        out["right"] = m.group(5).replace(".", " ").strip()
    return out


def junk_query(aq: dict) -> bool:
    """Hash/ID-only names (e.g. 'PARTY SEX 58e91c6191fa.720') never match; do not spend requests."""
    if len(aq["key"]) < 3:
        return True
    return any(_JUNK_TOKEN.fullmatch(t) for t in aq["key"].split())


_YEAR_TOKEN = re.compile(r"(?:19|20)\d{2}")


def _numbers(n: str) -> list[str]:
    nums = [str(int(t)) for t in n.split() if t.isdigit() and not _YEAR_TOKEN.fullmatch(t)]   # "02" == "2"
    return [] if nums == ["1"] else nums


def _word_swapped(na: str, nb: str) -> bool:
    """True when the two titles differ by a different WORD ('... November' vs '... September'),
    not by a plural/typo. Such a pair is another title, however close the character ratio is."""
    ta, tb = na.split(), nb.split()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb).get_opcodes():
        if tag == "replace" and i2 - i1 == 1 and j2 - j1 == 1:
            a, b = ta[i1], tb[j1]
            if a.isalpha() and b.isalpha() and min(len(a), len(b)) >= 3 \
                    and difflib.SequenceMatcher(None, a, b).ratio() < 0.7:
                return True
    return False


def similarity(a: Any, b: Any) -> float:
    """0..1. Different episode/part numbers ('Anal 9' vs 'Anal') or a swapped word never count as a close match."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb or compact(a) == compact(b):
        return 1.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    if _numbers(na) != _numbers(nb) or _word_swapped(na, nb):
        return min(ratio, 0.85)
    return ratio


def safe_url(v: Any) -> str:
    s = str(v or "").strip()
    return s if _URL.fullmatch(s) else ""


def _img(obj: Any, *keys: str) -> str:
    """First valid https URL from obj[key], where a value may be a str or {large,full,medium,small}."""
    if not isinstance(obj, dict):
        return ""
    for k in keys:
        v = obj.get(k)
        if isinstance(v, dict):
            for sub in ("large", "full", "medium", "small"):
                u = safe_url(v.get(sub))
                if u:
                    return u
        else:
            u = safe_url(v)
            if u:
                return u
    return ""


def hit_year(hit: dict) -> str:
    m = re.match(r"((?:19|20)\d{2})", str(hit.get("date") or hit.get("year") or ""))
    return m.group(1) if m else ""


def site_names(hit: dict) -> list[str]:
    out = []
    site = hit.get("site") if isinstance(hit.get("site"), dict) else {}
    for obj in (site, site.get("parent"), site.get("network")):
        if isinstance(obj, dict) and obj.get("name"):
            out.append(str(obj["name"]))
    return out


def site_matches(label: str, hit: dict) -> bool:
    cl = compact(label)
    if len(cl) < 3:
        return False
    for n in site_names(hit):
        cn = compact(n)
        if cn and (cn == cl or (len(cn) >= 4 and (cn in cl or cl in cn))):
            return True
    return False


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _rows(data: Any) -> list[dict]:
    rows = data.get("data") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def performers_match(label: str, hit: dict) -> bool:
    """'Ashley Woods & Silvia Dellai' → every name is a performer of the hit."""
    names = [n for n in re.split(r"\s*(?:&|,|\band\b|\bund\b|\+)\s*", label or "") if n.strip()]
    if not names:
        return False
    have = set()
    for p in hit.get("performers") or []:
        if isinstance(p, dict):
            have.add(norm(p.get("name")))
            if isinstance(p.get("parent"), dict):
                have.add(norm(p["parent"].get("name")))
    have.discard("")
    return all(norm(n) in have for n in names)


def _hit_strip_names(hit: dict) -> list[str]:
    """Performers and site names credited on the hit (normalised), longest first."""
    names = []
    for p in hit.get("performers") or []:
        if isinstance(p, dict):
            parent = p.get("parent") if isinstance(p.get("parent"), dict) else {}
            for n in (p.get("name"), parent.get("name")):
                if n and norm(n) and norm(n) not in names:
                    names.append(norm(n))
    for n in site_names(hit):
        if norm(n) and norm(n) not in names:
            names.append(norm(n))
    return sorted(names, key=len, reverse=True)


def _drop_name(tokens: list[str], name: str, from_end: bool) -> Optional[list[str]]:
    """Remove `name` from the start/end of the token list; spacing-insensitive ('NewGirlPOV' = 'New Girl POV')."""
    target = compact(name)
    seq = tokens[::-1] if from_end else tokens
    acc = ""
    for i, tok in enumerate(seq):
        acc = tok + acc if from_end else acc + tok
        if acc == target:
            rest = seq[i + 1:]
            return rest[::-1] if from_end else rest
        if not (target.endswith(acc) if from_end else target.startswith(acc)):
            return None
    return None


def perf_stripped_similarity(text: str, hit: dict) -> float:
    """'Performer Title', 'Site Performer Title' or 'Title Performer': remove performers and the site
    that are CREDITED ON THIS HIT from the start/end, then compare what is left with the hit title.
    The rest needs a title of its own (>= 8 characters)."""
    tokens = norm(text).split()
    names = _hit_strip_names(hit)
    for _ in range(5):
        for n in names:
            for from_end in (False, True):
                rest = _drop_name(tokens, n, from_end)
                if rest is not None and rest != tokens:
                    tokens = rest
                    break
            else:
                continue
            break
        else:
            break
    rest = " ".join(tokens)
    if len(compact(rest)) < 8:
        return 0.0
    return similarity(rest, hit.get("title") or "")


def score_hit(aq: dict, hit: dict, kind: str) -> float:
    title = hit.get("title") or ""
    best = similarity(aq["q"], title)
    if aq.get("date"):
        # Release name: same site and exact release date is the strong signal.
        if kind == "scene" and str(hit.get("date") or "")[:10] == aq["date"] and site_matches(aq["left"], hit):
            return 0.95
        return 0.0 if best < 1.0 else best
    if aq["left"]:
        if kind == "scene" and (site_matches(aq["left"], hit) or performers_match(aq["left"], hit)):
            best = max(best, similarity(aq["right"], title))
        if kind == "movie":
            # "Movie 3 - scene text": the DVD the scene belongs to.
            best = max(best, similarity(aq["left"], title) - 0.001)
    if aq.get("perf") and kind == "scene":
        # Variant "Performer Title" / "Site Performer Title": performers/site must be credited on the hit.
        ok = True
        if aq.get("perfs") and not (performers_match(aq["perfs"], hit) or site_matches(aq["perfs"], hit)):
            ok = False
        if aq.get("site") and not site_matches(aq["site"], hit):
            ok = False
        if ok:
            best = max(best, perf_stripped_similarity(aq["q"], hit))
    if aq.get("require_perfs"):
        # Round-2 variants built from performer names / performer lists: the hit must credit them.
        if kind != "scene" or not aq.get("perfs") or not performers_match(aq["perfs"], hit):
            return 0.0
    if aq.get("exact_date"):
        # Webcam recordings: the recording date must be the release date of the hit, exactly.
        if str(hit.get("date") or "")[:10] != aq["exact_date"]:
            return 0.0
    y = aq.get("year")
    hy = hit_year(hit)
    if y and hy and abs(int(y) - int(hy)) > 1:
        return 0.0
    return best


def pick_confident(aq: dict, data: Any, kind: str) -> Optional[dict]:
    scored = []
    for hit in _rows(data):
        if not _img(hit, "posters", "poster", "image", "background"):
            continue
        s = score_hit(aq, hit, kind)
        if s >= THRESHOLD:
            scored.append((s, hit))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    best_s, best = scored[0]
    for s, other in scored[1:]:
        if best_s - s <= TIE_DELTA and str(other.get("id")) != str(best.get("id")):
            return None  # ambiguous
    return best


def pick_performer(name: str, data: Any) -> Optional[dict]:
    """Exactly one performer whose name (or alias) equals the name."""
    target = norm(name)
    if not target:
        return None
    found = []
    for p in _rows(data):
        names = [p.get("name")] + list(p.get("aliases") or [])
        if any(norm(n) == target for n in names if isinstance(n, str)):
            found.append(p)
    ids = {str(p.get("id") or p.get("_id") or id(p)) for p in found}
    return found[0] if len(ids) == 1 else None


def performer_list(hit: dict) -> list[dict]:
    out, seen = [], set()
    for p in hit.get("performers") or []:
        if not isinstance(p, dict):
            continue
        parent = p.get("parent") if isinstance(p.get("parent"), dict) else {}
        name = str(parent.get("name") or p.get("name") or "").strip()[:80]
        if not name or norm(name) in seen:
            continue
        seen.add(norm(name))
        image = _img(parent, "face", "image") or _img(p, "face", "image")
        out.append({"name": name, "image": image})
        if len(out) >= PERFORMERS_MAX:
            break
    return out


def build_match(hit: dict, kind: str, score: float, now_iso: str) -> dict:
    poster = _img(hit, "posters", "poster", "image")
    background = _img(hit, "background", "background_back")
    if background == poster:
        background = ""
    site = site_names(hit)
    return {
        "status": "match",
        "checkedAt": now_iso,
        "source": kind,
        "tpdbId": str(hit.get("id") or "")[:64],
        "title": str(hit.get("title") or "")[:200],
        "site": site[0][:80] if site else "",
        "year": hit_year(hit),
        "poster": poster,
        "background": background,
        "overview": re.sub(r"\s+", " ", str(hit.get("description") or "")).strip()[:OVERVIEW_MAX],
        "performers": performer_list(hit),
        "score": round(score, 3),
    }


# ---------------------------------------------------------------------------
# HTTP client (throttled, capped)
# ---------------------------------------------------------------------------

class StopRun(Exception):
    """Stop this run (auth error, too many errors, cap or budget)."""


def stop_run_types() -> tuple:
    """StopRun classes to catch: this module's, plus adult_tpdb.StopRun if that is a separate copy."""
    types_: list = [StopRun]
    other = getattr(sys.modules.get("adult_tpdb"), "StopRun", None)
    if isinstance(other, type) and issubclass(other, BaseException) and other not in types_:
        types_.append(other)
    return tuple(types_)


class TpdbClient:
    def __init__(self, token: str, base: str = API_BASE, min_interval: float = DEFAULT_MIN_INTERVAL,
                 max_requests: int = DEFAULT_MAX_REQUESTS, budget_sec: float = DEFAULT_BUDGET_MIN * 60,
                 opener: Optional[Callable[..., Any]] = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._token = token
        self.base = base.rstrip("/")
        self.min_interval = max(0.0, min_interval)
        self.max_requests = max_requests
        self.calls = 0
        self.errors = 0
        self._consecutive = 0
        self._last = None
        self._sleep = sleep
        self._clock = clock
        self._deadline = clock() + budget_sec
        self._open = opener or urllib.request.urlopen

    def left(self) -> int:
        return self.max_requests - self.calls

    def _throttle(self) -> None:
        if self._last is not None:
            wait = self.min_interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def get(self, path: str, params: dict) -> Any:
        """Returns parsed JSON, or None on a non-fatal error. Raises StopRun to end the run."""
        if self.calls >= self.max_requests:
            raise StopRun("cap")
        if self._clock() >= self._deadline:
            raise StopRun("budget")
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(3):
            self._throttle()
            self.calls += 1
            req = urllib.request.Request(url, headers={
                "Authorization": "Bearer " + self._token,
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            })
            try:
                with self._open(req, timeout=HTTP_TIMEOUT) as resp:
                    raw = resp.read()
                self._consecutive = 0
                return json.loads(raw.decode("utf-8")) if raw else None
            except urllib.error.HTTPError as e:
                code = e.code
                if code in (401, 403):
                    raise StopRun(f"HTTP {code} (Schlüssel ungültig oder gesperrt?)")
                if code == 429 and attempt < 2 and self.calls < self.max_requests:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        wait = float(ra) if ra else 30.0
                    except ValueError:
                        wait = 30.0
                    self._sleep(min(max(wait, 1.0), 60.0))
                    continue
                if code == 404:
                    self._consecutive = 0
                    return {"data": []}
                err = f"HTTP {code}"
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                err = type(e).__name__
            self.errors += 1
            self._consecutive += 1
            if self._consecutive >= 5:
                raise StopRun(f"5 Fehler in Folge (zuletzt {err})")
            return None
        return None


# ---------------------------------------------------------------------------
# Lookup per title
# ---------------------------------------------------------------------------

def legacy_plan(aq: dict) -> list[tuple[str, str]]:
    """The requests the first-pass logic makes for one title: (kind, term)."""
    if aq.get("date"):
        return [("scene", aq["q"])]
    if aq["left"]:
        return [("scene", aq["q"]), ("movie", aq["left"])]
    return [("movie", aq["q"]), ("scene", aq["q"])]


def plan_of(aq: dict) -> list[tuple[str, str]]:
    return [tuple(x) for x in aq["plan"]] if aq.get("plan") else legacy_plan(aq)


def _plan_key(item: tuple[str, str]) -> tuple[str, str]:
    return item[0], norm(item[1])


def new_variants(aq: dict, variants: list[dict], done_extra: Any = ()) -> list[dict]:
    """Variants that would send at least one request the first pass did not already send
    (same words = same request, whatever the separators). done_extra: requests of earlier
    cleaning rounds that were already sent (round-2 retry of a miss marked clean=2)."""
    done = {_plan_key(i) for i in legacy_plan(aq)} | set(done_extra)
    return [v for v in variants if any(_plan_key(i) not in done for i in plan_of(v))]


def earlier_round_keys(name: Any, sites: frozenset, since_rev: int) -> set:
    """Request keys of the variants that cleaning rounds before `since_rev` produced."""
    out = set()
    if since_rev >= 3:
        for v in N.variants(name, sites):
            if int(v.get("rev", 2)) < since_rev:
                out |= {_plan_key(i) for i in plan_of(v)}
    return out


def lookup_title(client: TpdbClient, aq: dict, now_iso: str, variants: Any = (), skip_base: bool = False,
                 done_keys: Any = ()) -> Optional[dict]:
    """Return a cache record (match/miss), or None when a request failed (retry next run).

    variants: extra search specs (adult_names.variants); every hit is judged with the strict
    pick_confident of the spec that found it. skip_base: the first-pass requests were already
    asked in an earlier run (retry after better cleaning), so only new requests are sent.
    """
    runs: list[tuple[dict, list[tuple[str, str]], str]] = [(aq, legacy_plan(aq), "")]
    runs += [(v, plan_of(v), str(v.get("label") or "variant")) for v in variants or ()]
    asked: set = {_plan_key(i) for i in legacy_plan(aq)} if skip_base else set()
    asked |= set(done_keys or ())
    failed = False
    for spec, plan, via in runs:
        if not via and skip_base:
            continue
        for kind, term in plan:
            if _plan_key((kind, term)) in asked:
                continue
            asked.add(_plan_key((kind, term)))
            path = "/movies" if kind == "movie" else "/scenes"
            params = {"parse": term, "q": term} if spec.get("both") else {"parse": term}
            data = client.get(path, params)
            if data is None:
                failed = True
                continue
            hit = pick_confident(spec, data, kind)
            if hit:
                rec = build_match(hit, kind, score_hit(spec, hit, kind), now_iso)
                if via:
                    rec["via"] = via
                return rec
    if failed:
        return None
    return {"status": "miss", "checkedAt": now_iso}


def fill_performer_images(client: TpdbClient, rec: dict, perf_cache: dict, now: datetime, now_iso: str) -> None:
    for p in rec.get("performers") or []:
        if p.get("image"):
            continue
        k = norm(p["name"])
        cached = perf_cache.get(k)
        if cached and not is_expired(cached.get("checkedAt"), now, PERFORMER_RETRY_DAYS):
            p["image"] = cached.get("image") or ""
            continue
        if client.left() <= 0:
            return
        data = client.get("/performers", {"q": p["name"]})
        if data is None:
            continue
        hit = pick_performer(p["name"], data)
        img = (_img(hit, "face", "image") if hit else "")
        perf_cache[k] = {"image": img, "checkedAt": now_iso}
        p["image"] = img


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def parse_iso(s: Any) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_expired(ts: Any, now: datetime, days: int) -> bool:
    d = parse_iso(ts)
    return d is None or now - d >= timedelta(days=days)


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_cache(data_dir: Path) -> dict:
    doc = load_json(Path(data_dir) / CACHE_FILE, {})
    if not isinstance(doc, dict) or doc.get("version") != CACHE_VERSION:
        doc = {}
    return {"version": CACHE_VERSION,
            "titles": doc.get("titles") if isinstance(doc.get("titles"), dict) else {},
            "performers": doc.get("performers") if isinstance(doc.get("performers"), dict) else {},
            # performer-photo lookups of the cover fallback (adult_cover_fallback.py)
            "performerPhotos": doc.get("performerPhotos") if isinstance(doc.get("performerPhotos"), dict) else {}}


def save_cache(data_dir: Path, cache: dict, now_iso: str) -> Path:
    path = Path(data_dir) / CACHE_FILE
    doc = {"version": CACHE_VERSION, "updatedAt": now_iso,
           "titles": dict(sorted(cache["titles"].items())),
           "performers": dict(sorted(cache["performers"].items()))}
    if cache.get("performerPhotos"):
        doc["performerPhotos"] = dict(sorted(cache["performerPhotos"].items()))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    return path


def write_titles_file(data_dir: Path, groups: list, is_adult: Callable[[dict], bool], now_iso: str) -> int:
    """Called by sync_meta.py: list of adult provider items (key, name). Rewritten only when items change."""
    items = {}
    for g in groups:
        if not is_adult(g):
            continue
        for ref in g.get("refs") or []:
            if not isinstance(ref, dict):
                continue
            pid, typ, sid, name = ref.get("provider"), ref.get("type"), str(ref.get("id") or ""), ref.get("name")
            if pid and typ in ("movie", "series") and re.fullmatch(r"[0-9]+", sid) and name:
                items[f"{pid}:{typ}:{sid}"] = str(name)[:300]
    path = Path(data_dir) / TITLES_FILE
    old = load_json(path, {})
    if isinstance(old, dict) and old.get("items") == dict(sorted(items.items())):
        return len(items)
    doc = {"version": 1, "generatedAt": now_iso, "items": dict(sorted(items.items()))}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    return len(items)


def keep_cover_fallback(old: Any, rec: dict) -> None:
    """A TPDB re-check that is still a miss keeps an earlier performer/TMDB fallback cover."""
    if isinstance(old, dict) and isinstance(old.get("coverFallback"), dict) and "coverFallback" not in rec:
        rec["coverFallback"] = old["coverFallback"]


def known_sites(cache_titles: dict) -> frozenset:
    """Site names of the matches so far (compact): lets 'KnownSite Performer Title' be split."""
    return N.known_site_set(r.get("site") for r in cache_titles.values()
                            if isinstance(r, dict) and r.get("status") == "match" and r.get("site"))


def pending_queries(titles: dict, cache_titles: dict, now: datetime, sites: Optional[frozenset] = None) -> list[dict]:
    """Unique queries still to ask, in this order:
    1. never asked (newest stream id first),
    2. misses of an older cleaning version whose better search variants send NEW requests
       (retried once, only the new requests: skip_base),
    3. expired misses/matches (30 / 180 days).
    Each query carries `variants` (extra search specs) for the lookup."""
    best: dict[str, tuple] = {}
    for key, name in titles.items():
        aq = adult_query(name)
        if junk_query(aq):
            continue
        try:
            sid = int(key.rsplit(":", 1)[-1])
        except ValueError:
            sid = 0
        if aq["key"] not in best or sid > best[aq["key"]][0]:
            best[aq["key"]] = (sid, aq, name)
    if sites is None:
        sites = known_sites(cache_titles)
    fresh, upgrade, retry = [], [], []
    for k, (sid, aq, name) in best.items():
        rec = cache_titles.get(k)
        if not rec:
            fresh.append((sid, dict(aq, variants=N.variants(name, sites))))
            continue
        status = rec.get("status")
        stamp = parse_iso(rec.get("checkedAt")) or now
        prev_clean = int(rec.get("clean") or 1)
        if status == "miss" and prev_clean < CLEAN_VERSION:
            allv = N.variants(name, sites)
            if prev_clean >= 2:
                # round 1 variants were already sent: only variants of the newer round
                allv = [v for v in allv if int(v.get("rev", 2)) > prev_clean]
            nv = new_variants(aq, allv, earlier_round_keys(name, sites, prev_clean))
            if nv:
                upgrade.append((stamp, dict(aq, variants=nv, skip_base=True,
                                            done_keys=earlier_round_keys(name, sites, prev_clean))))
                continue
        if status == "miss" and is_expired(rec.get("checkedAt"), now, MISS_RETRY_DAYS):
            retry.append((stamp, dict(aq, variants=N.variants(name, sites))))
        elif status == "match" and is_expired(rec.get("checkedAt"), now, MATCH_REFRESH_DAYS):
            retry.append((stamp, dict(aq, variants=N.variants(name, sites))))
    fresh.sort(key=lambda x: -x[0])
    upgrade.sort(key=lambda x: x[0])
    retry.sort(key=lambda x: x[0])
    return [aq for _, aq in fresh] + [aq for _, aq in upgrade] + [aq for _, aq in retry]


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def coverage(data_dir: Path) -> dict:
    """Unique-query cover progress for the Manager. Counts only, never titles or URLs."""
    empty = {"titles": 0, "withCover": 0, "noMatch": 0, "pending": 0, "coveragePct": 0.0, "items": 0}
    titles_doc = load_json(Path(data_dir) / TITLES_FILE, {})
    items = titles_doc.get("items") if isinstance(titles_doc, dict) else None
    if not isinstance(items, dict) or not items:
        out = dict(empty)
        out["updatedAt"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        return out
    cache_titles = load_cache(data_dir)["titles"]
    unique: dict[str, dict] = {}
    for name in items.values():
        aq = adult_query(name)
        unique[aq["key"]] = aq
    with_cover = no_match = pending = 0
    for aq in unique.values():
        rec = cache_titles.get(aq["key"])
        cf = rec.get("coverFallback") if isinstance(rec, dict) else None
        if isinstance(rec, dict) and rec.get("status") != "match" and isinstance(cf, dict) \
                and cf.get("status") == "match" and safe_url(cf.get("poster")):
            with_cover += 1  # performer-photo / TMDB-adult fallback cover
            continue
        if junk_query(aq):
            no_match += 1
            continue
        st = rec.get("status") if isinstance(rec, dict) else None
        if st == "match":
            with_cover += 1
        elif st == "miss":
            no_match += 1
        else:
            pending += 1
    total = with_cover + no_match + pending
    return {
        "titles": total,
        "withCover": with_cover,
        "noMatch": no_match,
        "pending": pending,
        "coveragePct": round(100.0 * with_cover / total, 1) if total else 0.0,
        "items": len(items),
        "updatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }


def update_status(data_dir: Path, publish: bool = True) -> Path:
    """Write adult counts into data/status.json (keep existing TMDB fields). Never writes secrets."""
    path = Path(data_dir) / "status.json"
    doc: dict[str, Any] = {"version": 1}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                doc = loaded
        except Exception:
            pass
    doc["adult"] = coverage(data_dir)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=False, separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.replace(path)
    if publish:
        try:
            import sync_meta
            sync_meta.maybe_publish_live(doc, force=True)
        except Exception:
            log("Live-Status für Erwachsenenfilme übersprungen.")
    return path


def run_step(data_dir: Path, token: Optional[str] = None, client: Optional[TpdbClient] = None,
             now: Optional[datetime] = None, stashdb_client=None, stashdb_token: Optional[str] = None,
             fansdb_client=None, fansdb_token: Optional[str] = None,
             cover_fallbacks: Optional[bool] = None, fallback_clients: Optional[dict] = None) -> dict:
    """Never raises. Returns counts.

    StashDB is only initialised from STASHDB_API_KEY in the production path
    (neither a TPDB client nor a TPDB token was passed in). Tests therefore
    never hit the live API. Pass stashdb_client or stashdb_token to exercise it.
    An empty stashdb_token skips the fallback (same as a missing secret).

    Cover fallbacks (performer photo, TMDB adult) run last in the production path.
    Tests that pass a client/token do not run them unless cover_fallbacks=True;
    fallback_clients may inject mocked clients (perf_tpdb, perf_stash, tmdb).
    """
    stats = {"pending": 0, "upgraded": 0, "asked": 0, "matched": 0, "missed": 0, "failed": 0, "requests": 0, "stopped": "",
             "stashdbPending": 0, "stashdbAsked": 0, "stashdbMatched": 0, "stashdbMissed": 0,
             "stashdbFailed": 0, "stashdbRequests": 0, "stashdbStopped": "",
             "fansdbPending": 0, "fansdbAsked": 0, "fansdbMatched": 0, "fansdbMissed": 0,
             "fansdbFailed": 0, "fansdbRequests": 0, "fansdbStopped": ""}
    data_dir = Path(data_dir)
    cache: Optional[dict] = None
    now_iso = ""
    try:
        now = now or datetime.now(timezone.utc)
        now_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        titles_doc = load_json(data_dir / TITLES_FILE, {})
        titles = titles_doc.get("items") if isinstance(titles_doc, dict) else None
        if not isinstance(titles, dict) or not titles:
            log("Keine Erwachsenen-Titelliste (data/adult-titles.json) – nichts zu tun.")
            return stats
        cache = load_cache(data_dir)
        # Production (main()) passes neither a client nor a token; only then
        # may we read STASHDB_API_KEY from the environment.
        production = client is None and token is None
        todo = pending_queries(titles, cache["titles"], now)
        stats["pending"] = len(todo)
        min_interval = env_float("TPDB_MIN_INTERVAL_SEC", DEFAULT_MIN_INTERVAL)
        max_requests = int(env_float("TPDB_MAX_REQUESTS", DEFAULT_MAX_REQUESTS))
        budget_sec = env_float("TPDB_BUDGET_MIN", DEFAULT_BUDGET_MIN) * 60
        if client is None:
            token = (token if token is not None else os.environ.get("TPDB_API_KEY", "")).strip()
            if not token:
                log("TPDB_API_KEY fehlt – Schritt übersprungen.")
            else:
                client = TpdbClient(
                    token,
                    base=os.environ.get("TPDB_API_BASE", API_BASE).strip() or API_BASE,
                    min_interval=min_interval,
                    max_requests=max_requests,
                    budget_sec=budget_sec,
                )
        if client is not None:
            log(f"{len(titles)} Erwachsenen-Einträge, {len(todo)} Suchbegriffe offen, "
                f"höchstens {client.max_requests} Anfragen in diesem Lauf.")
            try:
                for aq in todo:
                    if client.left() <= 0:
                        raise StopRun("cap")
                    rec = lookup_title(client, aq, now_iso, variants=aq.get("variants") or (),
                                       skip_base=bool(aq.get("skip_base")),
                                       done_keys=aq.get("done_keys") or ())
                    stats["asked"] += 1
                    if aq.get("skip_base"):
                        stats["upgraded"] += 1
                    if rec is None:
                        stats["failed"] += 1
                        continue
                    rec["clean"] = CLEAN_VERSION
                    old = cache["titles"].get(aq["key"])
                    if rec["status"] == "miss" and isinstance(old, dict) and isinstance(old.get("fallback"), dict):
                        # keep what the fallback sources already tried; they retry with the new variants
                        rec["fallback"] = old["fallback"]
                    if rec["status"] == "miss":
                        keep_cover_fallback(old, rec)
                    if rec["status"] == "match":
                        try:
                            fill_performer_images(client, rec, cache["performers"], now, now_iso)
                        except StopRun:
                            cache["titles"][aq["key"]] = rec
                            stats["matched"] += 1
                            raise
                        stats["matched"] += 1
                    else:
                        stats["missed"] += 1
                    cache["titles"][aq["key"]] = rec
            except StopRun as e:
                stats["stopped"] = str(e)
                log(f"Lauf beendet: {e}.")
            stats["requests"] = client.calls
            save_cache(data_dir, cache, now_iso)
            total_match = sum(1 for r in cache["titles"].values() if r.get("status") == "match")
            log(f"Fertig: {stats['asked']} gefragt (davon {stats['upgraded']} Wiederholungen mit besserer Bereinigung), "
                f"{stats['matched']} Treffer, {stats['missed']} ohne Treffer, "
                f"{stats['failed']} Fehler, {client.calls} Anfragen; im Cache {total_match} Treffer.")

        # StashDB fallback: only status=miss (never junk, never unasked pending).
        import adult_stashdb as S
        if stashdb_client is None:
            if stashdb_token is not None:
                s_token = stashdb_token.strip()
            elif production:
                s_token = os.environ.get("STASHDB_API_KEY", "").strip()
                if not s_token:
                    S.log("STASHDB_API_KEY fehlt – StashDB übersprungen.")
            else:
                s_token = ""
            if stashdb_client is None and (stashdb_token is not None or production) and not (stashdb_token is None and not production):
                left, remain = S.remaining_from(client, max_requests, budget_sec)
                if s_token and left > 0 and remain > 0:
                    stashdb_client = S.maybe_client(s_token, left, remain, min_interval)
                elif s_token:
                    S.log("Kein Restbudget für StashDB in diesem Lauf.")
        if stashdb_client is not None:
            try:
                S.run_fallback(cache, titles, stashdb_client, now, now_iso, stats)
            except stop_run_types() as e:
                stats["stashdbStopped"] = str(e)
                S.log(f"Lauf beendet: {e}.")
            stats["stashdbRequests"] = stashdb_client.calls
            save_cache(data_dir, cache, now_iso)
            total_match = sum(1 for r in cache["titles"].values() if r.get("status") == "match")
            S.log(f"Fertig: {stats['stashdbAsked']} gefragt, {stats['stashdbMatched']} Treffer, "
                  f"{stats['stashdbMissed']} ohne Treffer, {stats['stashdbFailed']} Fehler, "
                  f"{stashdb_client.calls} Anfragen; im Cache {total_match} Treffer.")

        # Optional third source: FansDB (stash-box, own invite-only key). Only with FANSDB_API_KEY
        # (or an explicit client/token in tests); whatever is left of the shared budget.
        if fansdb_client is None:
            f_token = ""
            if fansdb_token is not None:
                f_token = fansdb_token.strip()
            elif production:
                f_token = os.environ.get("FANSDB_API_KEY", "").strip()
                if not f_token:
                    S.log("FANSDB_API_KEY fehlt – FansDB übersprungen.")
            if f_token:
                left, remain = S.remaining_from(stashdb_client or client, max_requests, budget_sec)
                fans_cap = env_float("FANSDB_BUDGET_MIN", DEFAULT_FANSDB_BUDGET_MIN) * 60
                if fans_cap > 0:
                    remain = min(remain, fans_cap)
                if left > 0 and remain > 0:
                    fansdb_client = S.maybe_client(
                        f_token, left, remain, min_interval,
                        base=os.environ.get("FANSDB_API_BASE", "").strip() or S.FANSDB_API)
                else:
                    S.log("Kein Restbudget für FansDB in diesem Lauf.")
        if fansdb_client is not None:
            # Also cap a client that was passed in (tests); harmless for the one created above.
            fans_cap = env_float("FANSDB_BUDGET_MIN", DEFAULT_FANSDB_BUDGET_MIN) * 60
            if fans_cap > 0 and hasattr(fansdb_client, "_deadline") and hasattr(fansdb_client, "_clock"):
                try:
                    fansdb_client._deadline = min(fansdb_client._deadline, fansdb_client._clock() + fans_cap)
                except Exception:
                    pass
            try:
                S.run_fallback(cache, titles, fansdb_client, now, now_iso, stats, fb_key="fansdb", stat_prefix="fansdb")
            except stop_run_types() as e:
                stats["fansdbStopped"] = str(e)
                S.log(f"FansDB-Lauf beendet: {e}.")
            stats["fansdbRequests"] = fansdb_client.calls
            save_cache(data_dir, cache, now_iso)
            total_match = sum(1 for r in cache["titles"].values() if r.get("status") == "match")
            S.log(f"FansDB fertig: {stats['fansdbAsked']} gefragt, {stats['fansdbMatched']} Treffer, "
                  f"{stats['fansdbMissed']} ohne Treffer, {stats['fansdbFailed']} Fehler, "
                  f"{fansdb_client.calls} Anfragen; im Cache {total_match} Treffer.")

        # Cover fallbacks: performer photo (TPDB/StashDB), then TMDB include_adult.
        # Only titles that are still unmatched. Own small budget; never fails the job.
        if cache is not None and (cover_fallbacks if cover_fallbacks is not None else production):
            try:
                import adult_cover_fallback as F
                injected = dict(fallback_clients or {})
                stats["coverFallback"] = F.run_fallbacks(
                    data_dir, cache, titles, now, now_iso, production=production,
                    tpdb_scene_client=client, stash_scene_client=stashdb_client,
                    fans_scene_client=fansdb_client, **injected)
            except Exception as e:
                log(f"Cover-Fallbacks übersprungen ({type(e).__name__}).")
    except Exception as e:  # never fail the workflow
        stats["stopped"] = f"error {type(e).__name__}"
        log(f"Unerwarteter Fehler ({type(e).__name__}) – bisheriger Stand wird übernommen, Sync bleibt unberührt.")
        if cache is not None:
            try:
                if client is not None:
                    stats["requests"] = client.calls
                save_cache(data_dir, cache, now_iso or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"))
                total_match = sum(1 for r in cache["titles"].values() if r.get("status") == "match")
                log(f"Zwischenstand gespeichert: {stats['asked']} gefragt, {stats['matched']} Treffer, "
                    f"{stats['missed']} ohne Treffer, {stats['failed']} Fehler, "
                    f"{stats['requests']} Anfragen, StashDB {stats['stashdbAsked']} gefragt / "
                    f"{stats['stashdbMatched']} Treffer; im Cache {total_match} Treffer.")
            except Exception:
                log("Zwischenstand konnte nicht geschrieben werden.")
    finally:
        try:
            update_status(data_dir)
        except Exception:
            log("Stand für die Manager-Leiste konnte nicht geschrieben werden.")
    return stats


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Adult covers from ThePornDB (non-fatal)")
    p.add_argument("--data-dir", type=Path, default=SCRIPT_DIR.parent / "data")
    run_step(p.parse_args(argv).data_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
