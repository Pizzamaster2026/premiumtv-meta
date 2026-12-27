#!/usr/bin/env python3
"""Recent covers feed for the PremiumTV Manager ("Eigene Cover" -> "Neu gefunden").

Writes data/recent-covers.json (public, read by the Manager) and
data/recent-covers-seen.json (baseline of every cover that already existed, so a
cover is only reported as new once). Offline: reads data/ only, no network.

Rules
- A cover is "new" when its identity was not in the baseline yet.
- foundAt of an item already listed is preserved across exports.
- foundAt of a newly found cover is its real timestamp (TMDB updatedAt, adult
  checkedAt / coverFallback.checkedAt) when that is plausible, otherwise the
  export time.
- First run (no baseline): the baseline is seeded with every current cover and
  the list is filled with the covers that carry the newest real timestamps, so
  the Manager shows real recently found covers right away.
- At most LIMIT items, newest first, with per-type caps (movie/series/adult) so
  adult covers are not buried by thousands of TMDB movies. Unused quota is
  filled with the newest remaining items of any type.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

LIMIT = 200
CAPS = {"movie": 80, "series": 40, "adult": 80}
TYPES = ("movie", "series", "adult")
TMDB_IMG = "https://image.tmdb.org/t/p/w500"
FEED_NAME = "recent-covers.json"
SEEN_NAME = "recent-covers-seen.json"
FALLBACK_SOURCES = ("tpdb-performer", "stashdb-performer", "tmdb-adult")
ADULT_SOURCE = {
    "scene": "tpdb-scene", "tpdb-scene": "tpdb-scene", "movie": "tpdb-movie", "tpdb-movie": "tpdb-movie",
    "stashdb-scene": "stashdb", "fansdb-scene": "fansdb",
    "tpdb-performer": "performer", "stashdb-performer": "performer", "tmdb-adult": "tmdb-adult",
}
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
POSTER_PATH_RE = re.compile(r"/[\w.-]+\.(?:jpg|jpeg|png|webp)")
HTTPS_RE = re.compile(r"https://[A-Za-z0-9.-]+/[^\s\"'<>]{1,480}")
PROVIDER_KEY_RE = re.compile(r"(premiumtv|one):(movie|series):[0-9]+")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(value) -> str:
    s = str(value or "")
    if not ISO_RE.match(s):
        return ""
    return s[:19] + "Z"


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, obj) -> bool:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    try:
        if path.read_bytes() == raw:
            return False
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return True


def digest(identity: str) -> str:
    return hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]


def tmdb_covers(data_dir: Path) -> dict:
    out = {}
    for f in sorted(glob.glob(str(data_dir / "meta-*.json"))):
        data = read_json(Path(f))
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            continue
        for key, e in entries.items():
            if not isinstance(e, dict):
                continue
            poster = e.get("posterPath")
            if not isinstance(poster, str) or not POSTER_PATH_RE.fullmatch(poster):
                continue
            typ = "series" if e.get("type") in ("tv", "series") else "movie"
            title = str(e.get("title") or e.get("originalTitle") or "").strip()[:200]
            if not title:
                continue
            ident = f"{typ}:{key}"
            out[ident] = {
                "title": title, "type": typ, "source": "tmdb", "poster": TMDB_IMG + poster,
                "key": str(key), "ts": iso(e.get("updatedAt")),
            }
    return out


def adult_covers(data_dir: Path) -> dict:
    titles_doc = read_json(data_dir / "adult-titles.json")
    titles = titles_doc.get("items") if isinstance(titles_doc, dict) else None
    cache_doc = read_json(data_dir / "adult-tpdb.json")
    cache = cache_doc.get("titles") if isinstance(cache_doc, dict) else None
    if not isinstance(titles, dict) or not isinstance(cache, dict) or not cache:
        return {}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from adult_tpdb import adult_query
    except Exception:
        return {}
    out = {}
    for pkey in sorted(titles):
        name = titles[pkey]
        if not PROVIDER_KEY_RE.fullmatch(str(pkey)) or not isinstance(name, str):
            continue
        try:
            qkey = adult_query(name)["key"]
        except Exception:
            continue
        r = cache.get(qkey)
        if not isinstance(r, dict):
            continue
        src_raw, ts = "", ""
        if r.get("status") == "match":
            src_raw, ts = str(r.get("source") or "scene"), iso(r.get("checkedAt"))
            poster = r.get("poster")
        else:
            cf = r.get("coverFallback")
            if not (isinstance(cf, dict) and cf.get("status") == "match" and cf.get("source") in FALLBACK_SOURCES):
                continue
            src_raw, ts = cf["source"], iso(cf.get("checkedAt"))
            poster = cf.get("poster")
        if not isinstance(poster, str) or not HTTPS_RE.fullmatch(poster):
            continue
        ident = "adult:" + qkey
        if ident in out:
            # Same scene under several provider titles: keep the first provider key.
            continue
        title = re.sub(r"^\s*\(XXX-?\)\s*", "", name).strip()[:200] or qkey
        out[ident] = {
            "title": title, "type": "adult", "source": ADULT_SOURCE.get(src_raw, "tpdb-scene"),
            "poster": poster, "key": str(pkey), "ts": ts,
        }
    return out


def select(items: list, limit: int = LIMIT, caps: dict = CAPS) -> list:
    ordered = sorted(items, key=lambda x: (x["foundAt"], x["type"], x["key"]), reverse=True)
    chosen, used, taken = [], {t: 0 for t in TYPES}, set()
    for it in ordered:
        t = it["type"]
        if used.get(t, 0) < caps.get(t, limit) and len(chosen) < limit:
            chosen.append(it)
            taken.add(id(it))
            used[t] = used.get(t, 0) + 1
    for it in ordered:
        if len(chosen) >= limit:
            break
        if id(it) not in taken:
            chosen.append(it)
            taken.add(id(it))
    chosen.sort(key=lambda x: (x["foundAt"], x["type"], x["key"]), reverse=True)
    return chosen


def build(data_dir: Path, now: str | None = None) -> dict:
    now = now or utc_now()
    current = tmdb_covers(data_dir)
    current.update(adult_covers(data_dir))

    prev_doc = read_json(data_dir / FEED_NAME)
    prev_items = prev_doc.get("items") if isinstance(prev_doc, dict) else None
    previous = {}
    for it in prev_items if isinstance(prev_items, list) else []:
        if isinstance(it, dict) and it.get("type") in TYPES and it.get("key"):
            previous[(it["type"], str(it["key"]), str(it.get("title") or ""))] = it
            previous.setdefault((it["type"], str(it["key"])), it)

    seen_doc = read_json(data_dir / SEEN_NAME)
    first_run = not (isinstance(seen_doc, dict) and isinstance(seen_doc.get("seen"), list))
    seen = set() if first_run else set(str(x) for x in seen_doc["seen"])

    listed = []
    for ident, c in current.items():
        h = digest(ident)
        prev = previous.get((c["type"], c["key"], c["title"])) or previous.get((c["type"], c["key"]))
        if prev is not None and iso(prev.get("foundAt")):
            found = iso(prev.get("foundAt"))
        elif first_run or h not in seen:
            ts = c["ts"]
            # A real timestamp in the future (clock skew) is not trusted.
            found = ts if ts and ts <= now else ("" if first_run else now)
            if first_run and not found:
                continue
        else:
            continue  # already known, fell out of the list earlier
        listed.append({"title": c["title"], "type": c["type"], "source": c["source"],
                       "poster": c["poster"], "foundAt": found, "key": c["key"], "_id": ident})

    # Deduplicate by (type, key) and by (type, title).
    listed.sort(key=lambda x: (x["foundAt"], x["_id"]), reverse=True)
    uniq, seen_keys, seen_titles = [], set(), set()
    for it in listed:
        k1 = (it["type"], it["key"])
        k2 = (it["type"], it["title"].casefold())
        if k1 in seen_keys or k2 in seen_titles:
            continue
        seen_keys.add(k1)
        seen_titles.add(k2)
        uniq.append(it)

    chosen = select(uniq)
    for it in chosen:
        it.pop("_id", None)
    counts = {"all": len(chosen)}
    for t in TYPES:
        counts[t] = sum(1 for it in chosen if it["type"] == t)

    feed_path = data_dir / FEED_NAME
    body = {"version": 1, "counts": counts, "items": chosen}
    old_body = None
    if isinstance(prev_doc, dict):
        old_body = {"version": prev_doc.get("version"), "counts": prev_doc.get("counts"), "items": prev_doc.get("items")}
    if old_body == body and iso(prev_doc.get("updatedAt")):
        updated = prev_doc["updatedAt"]
    else:
        updated = now
    feed = {"version": 1, "updatedAt": updated, "counts": counts, "items": chosen}
    write_json(feed_path, feed)

    new_seen = sorted(seen | {digest(i) for i in current})
    write_json(data_dir / SEEN_NAME, {"version": 1, "seen": new_seen})
    return feed


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", type=Path, default=Path("data"))
    args = p.parse_args()
    t0 = time.time()
    feed = build(args.data_dir)
    print("recent covers:", json.dumps(feed["counts"]), f"({time.time() - t0:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
