#!/usr/bin/env python3
"""Cover fallbacks for adult titles that no scene source (TPDB, StashDB, FansDB) matched.

Option 2  performer photo: a performer name found in the title is looked up on
          ThePornDB (/performers?q=) and StashDB (searchPerformer). Only an exact
          (normalised) name or alias match of exactly one performer with a portrait
          is accepted.  source "tpdb-performer" / "stashdb-performer".
Option 1  TMDB movie search with include_adult=true for titles that look like real
          movie titles. Strict title similarity, poster_path required.
          source "tmdb-adult".

Storage: the scene record stays a miss (status "miss"), so the normal scene
retries (TPDB after 30 days, StashDB/FansDB fallbacks) keep running and a later
scene match simply replaces the record. The fallback cover lives next to it:

    titles[key]["coverFallback"] = {status: "match", source, poster, title,
                                    performers: [{name, image}], checkedAt, ...}
    titles[key]["fallback"]["performer" | "tmdbAdult"] = {status: "miss", checkedAt, v}

Performer lookups are cached per performer name in adult-tpdb.json under
"performerPhotos", so each name is asked once and reused for every title.

Runs at the end of adult_tpdb.run_step with its own small budget
(ADULT_FALLBACK_MAX_REQUESTS / ADULT_FALLBACK_BUDGET_MIN). Never raises.
Logs contain counts only.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Optional

import adult_tpdb as T

FALLBACK_VERSION = 1
FALLBACK_RETRY_DAYS = 30
PERFORMER_HIT_REFRESH_DAYS = 180
PERFORMER_MISS_RETRY_DAYS = 60
DEFAULT_MAX_REQUESTS = 400
DEFAULT_BUDGET_MIN = 3.0
TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p/w500"
TMDB_THRESHOLD = 0.9
SOURCES = ("tpdb-performer", "stashdb-performer", "tmdb-adult")
MAX_CANDIDATES = 6

STASH_PERFORMER_QUERY = """
query SearchPerformer($t: String!) {
  searchPerformer(term: $t, limit: 8) { id name aliases images { url } }
}
"""


def log(msg: str) -> None:
    print(f"[ADULT-FALLBACK] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Performer name candidates
# ---------------------------------------------------------------------------

_STOP_TEXT = '''
the and with for from pov milf teen teens compilation vol fuck fucking fucked cock ass anal big hot sexy
girl girls blonde brunette latina asian ebony cum creampie blowjob gangbang threesome lesbian lesbians solo
casting couch stepmom stepsis step sister mom daughter wife slut sluts public hotel bedroom shower kitchen
office first time new young old mature busty petite curvy thick natural tits boobs pussy wet horny slutty xxx
4k uhd club film completo dvdrip mp4 avi wmv webcams webcam live chat show model amateur amateurs german
deutsch user usersex interview trailer behind best collection edition special presents production productions
studios scene scenes part bonus full movie movies video videos after hours naked fun italian french spanish
czech russian japanese thai indian arab redhead bbw squirt squirting massage parlor bangkok dream kayden
clubseventeen ftv ftvgirls barely legal my your her his our their its this that all not out into over one two
three four five six seven eight nine ten day night morning evening love sex hard rough wild crazy sweet little
bad good dirty nasty whores nympho nymphos housewives housewife cougar cougars granny grannies moms mommy
stepmoms babes babe beauty beauties doll dolls star stars super mega ultra very more most only just like gets
get got takes take wants want needs need loves lust lustful desire desires fantasy fantasies secret secrets
private privates personal home house room party parties story stories diary diaries adventures adventure
chronicles files case volume disc disk extras extra feature features fullhd logo sbs ff ge sd sub eng en de
fr it es oil oiled slippery soapy nuru happy ending sensual erotic erotica porno porn parody parodies
les gros seins infirmiere la le de du des et un une pour avec dans sur au aux mon ma mes ton ta ses son ce
cette qui que est dei maiali videopornoitaliano com www net org biz info hd xxx1 xxx2 bei mit und der die das
dem den ein eine einer zum zur im am vom fur auf ist sie er wir ihr mich dich sich nicht auch noch schon
wenn wie was wer wo mein meine dein deine kein keine alle mehr sehr hier dort dann aber oder als nur mal
hochzeit quickie college skinny climate change brain melts perfect fucktoy gamer hot gorgeous cute super
year old loves fucked rough dare you nutting mouth problem problems doggystyle creampied facial facials
cumshot cumshots swallow swallowing deepthroat deep throat blowjobs handjob handjobs footjob footjob
threesomes foursome orgy orgies group sex toys toy dildo dildos vibrator stockings lingerie panties thong
bikini pool beach car taxi bus train school teacher nurse doctor boss secretary maid cheerleader student
students babysitter neighbour neighbor landlord plumber delivery guy boy boys man men woman women lady
ladies couple couples husband husbands friend friends boyfriend girlfriend roommate roommates stranger
strangers guy guys dude bros bro buddy mister mr mrs miss dr sir lady aunt uncle daddy grandpa
black white red pink blue green yellow brown golden silver dark light pale tan tanned
big small large huge tiny giant long short tall round tight loose open closed
real reality fake faux true actual original official uncut uncensored censored remastered
hdrip webrip brrip dvd bd bluray blur iphone mobile phone cam ripped rip
episode episodes ep eps season seasons chapter chapters vol vols pt pts
recording recordings recorded record camshow shows showing shown
free gratis premium vip plus pro max
german deutsche deutsche deutsch pornos porno
in on at by of to me my an as is be it up so do no or if we us am em off had has have did does was were
con si fa tutto cosi come piace dal culo alla bocca il del di dei da ai gli che non per piu molto
workout post interracial stud newbie enjoys shares loaned loaned seized seize pays patience absolute stunner
sexual passion chubby jog motion world times innocent initiation throbbing tit blindfolded hotwife ginger xxxmas
miracle reading script flop results talk dessert spunk satisfies gang bang glory hole foot fetish double penetration
trouble high class wall street great british breakfast table picked took player desk nailed destroyed evolved fights
bitches abroad nordiska amatorer grazie nonna incesti italiani sesso settimo paradiso mieses schwein unglaublicher
deal lige dreiloch wichsanleitung celebrities anniversary brazil xposed carefree sexuality blacks blondes brazil
'''

STOP = frozenset(_STOP_TEXT.split())

_PREFIX = re.compile(r"^\s*\(\s*XXX\s*-?\s*\)\s*", re.I)
_HASH = re.compile(r"(?i)\b[0-9a-f]{10,}(?:\.\d{3,4})?\b|\b\d{9,}(?:\.\d{3,4})?\b")
_NAME_WORD = r"[A-Z\u00c0-\u00dd][a-z\u00e0-\u00ff'\-]+"


def body(raw: Any) -> str:
    return _PREFIX.sub("", str(raw or ""), count=1).strip()


def junk_category(raw: Any) -> str:
    """Category of a title that adult_tpdb.junk_query() skips (same rules as the cover analysis)."""
    b = body(raw)
    key = T.adult_query(raw)["key"]
    if len(key) < 3:
        if re.search(r"[\u0370-\u03ff]", b):
            return "junk_greek_title_lost_in_cleaning"
        if re.fullmatch(r"\W*\d+\W*", b):
            return "junk_numeric_only"
        return "junk_short_other"
    if re.search(r"\(\s*[A-Za-z][^)]*\)", b) and re.search(r"\b(19|20)\d{6}\b", b):
        return "junk_dated_release_with_performers"
    rest = _HASH.sub(" ", b)
    words = re.findall(r"[A-Za-z\u00c0-\u00ff]{2,}", rest)
    if re.search(r"(?i)nubiles|orgasmabuse|nubilefilms", b) and re.search(r"\d{6}[A-Z]", b):
        return "junk_concat_nubiles_release"
    if len(words) >= 4:
        return "junk_named_with_code"
    return "junk_site_plus_hash_or_id"


NAMED_JUNK = frozenset({"junk_dated_release_with_performers", "junk_named_with_code", "junk_concat_nubiles_release"})


def _split_camel(s: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)


def ok_name(n: str, vocab: Optional[set] = None) -> bool:
    toks = n.split()
    if vocab and n in vocab and 1 <= len(toks) <= 3:
        return True
    if len(toks) < 2 or len(toks) > 3:
        return False
    if any(t in STOP for t in toks):
        return False
    if any(len(t) < 2 or not t.isalpha() for t in toks):
        return False
    return True


def known_performers(cache_titles: dict) -> set:
    """Normalised performer names (2+ words) credited on scene matches so far."""
    out = set()
    for r in cache_titles.values():
        if not isinstance(r, dict) or r.get("status") != "match":
            continue
        for p in r.get("performers") or []:
            if isinstance(p, dict):
                n = T.norm(p.get("name") or "")
                if len(n) >= 5 and " " in n:
                    out.add(n)
    return out


def performer_candidates(raw: Any, vocab: Optional[set] = None, sites: Optional[set] = None) -> list[str]:
    """Normalised performer-name candidates from a provider title, best evidence first.
    sites: known site names (normalised); a candidate equal to a site is dropped unless it is a known performer."""
    vocab = vocab or set()
    sites = sites or set()
    b = body(raw)
    if not b:
        return []
    strong: list[str] = []
    weak: list[str] = []
    # bracket performer list: "Site - 20120703 - ( Malena Morgan & Hayden Hawkens ) - Title"
    for m in re.finditer(r"\(\s*([A-Za-z][^)]*)\)", b):
        for p in re.split(r",|&|\band\b|\bund\b", m.group(1)):
            p = p.strip()
            if p:
                strong.append(p)
    bb = b.replace("_", " ").replace(".", " ") if b.count(".") >= 2 and " " not in b else b.replace("_", " ")
    parts = re.split(r"\s+[-\u2013]\s+", bb)
    if len(parts) >= 2:
        for idx in (0, 1, -1):
            p = re.sub(r"^\[[^\]]*\]\s*", "", parts[idx].strip()).strip()
            if re.fullmatch(rf"{_NAME_WORD}(?:\s+{_NAME_WORD}){{1,2}}", p):
                strong.append(p)
    m = re.match(r"^(.{3,80}?)\s+[-\u2013]\s+", bb)
    if m and "," in m.group(1):
        for p in m.group(1).split(","):
            strong.append(re.sub(r"^.*?\]\s*", "", p).strip())
    m = re.search(rf"(?i:scene)\s*\d+\.?\s+({_NAME_WORD}(?:\s+{_NAME_WORD})+)", b)
    if m:
        strong.append(m.group(1))
    # "BO, Kayden Kross" / "..., Gracie Glam"
    for m in re.finditer(rf",\s*({_NAME_WORD}\s+{_NAME_WORD})\b", bb):
        strong.append(m.group(1))
    # dotted lowercase release names: site.24.06.24.nicole.kitt.and.penny.barber.dirty...
    if b.count(".") >= 3 and " " not in b:
        toks = b.lower().split(".")
        i = 0
        while i < len(toks) and not toks[i].isdigit():
            i += 1
        while i < len(toks) and toks[i].isdigit():
            i += 1
        seg: list[str] = []
        segs: list[list[str]] = []
        for t in toks[i:]:
            if t in ("and", "with", "vs"):
                segs.append(seg)
                seg = []
            else:
                seg.append(t)
        segs.append(seg)
        for s in segs:
            for ln in (2, 3):
                if len(s) >= ln:
                    strong.append(" ".join(w.title() for w in s[:ln]))
    for m in re.finditer(r"\b([A-Z][a-z]+)_([A-Z][a-z]+)\b", b):
        strong.append(m.group(1) + " " + m.group(2))
    # nubiles concat: Nubiles190310ElinaHolmRedFoxXXX
    m = re.match(r"(?i)^(nubiles|nubilefilms|orgasmabuse)\d{6}(.+?)XXX$", b)
    if m:
        w = _split_camel(m.group(2)).split()
        for ln in (2, 3):
            if len(w) >= ln:
                strong.append(" ".join(w[:ln]))
    # known performers credited on earlier scene matches
    kb = " " + T.norm(b.replace("_", " ").replace(".", " ")) + " "
    for v in sorted(vocab, key=len, reverse=True):
        if " " + v + " " in kb:
            strong.append(v)
    # weaker evidence
    for m in re.finditer(r"\b([A-Z][a-z]+)([A-Z][a-z]+)\b", b):
        weak.append(m.group(1) + " " + m.group(2))
    for m in re.finditer(rf"\b({_NAME_WORD})\s+({_NAME_WORD})\b", bb):
        weak.append(m.group(1) + " " + m.group(2))
    for m in re.finditer(rf"\b({_NAME_WORD})\s+({_NAME_WORD})\s+({_NAME_WORD})\b", bb):
        weak.append(" ".join(m.groups()))
    for m in re.finditer(r"\b([A-Z][a-z]+)\.([A-Z][a-z]+)\b", b):
        weak.append(m.group(1) + " " + m.group(2))
    for m in re.finditer(r"\b([A-Z]{3,})\s+([A-Z]{3,})\b", bb):
        weak.append(m.group(1).title() + " " + m.group(2).title())
    m = re.match(r"^\s*([A-Za-z]+)\s+HD\s+([a-z]+)\s+([a-z]+)\s*$", b)
    if m:
        weak.append(m.group(2).title() + " " + m.group(3).title())
    m = re.match(r"(?i)^stars\s+([a-z]+)\s+([a-z]+)\s*$", b)
    if m:
        weak.append(m.group(1).title() + " " + m.group(2).title())
    out: list[str] = []
    for p in strong + weak:
        n = T.norm(p)
        if not n or n in out:
            continue
        if not ok_name(n, vocab):
            continue
        if n in sites and n not in vocab:
            continue
        out.append(n)
        if len(out) >= MAX_CANDIDATES:
            break
    return out


# ---------------------------------------------------------------------------
# TMDB movie-title filter
# ---------------------------------------------------------------------------

_EXT = re.compile(r"(?i)\.(mp4|avi|wmv|mkv|mov|flv|webm|m4v)\b")
_TIMESTAMP = re.compile(r"\b\d{1,2}[-_.]\d{2}[-_.]\d{2}\b|\b\d{4}[-.]\d{2}[-.]\d{2}\b|\b(19|20)\d{6}\b")
_DATE_WORDS = re.compile(r"(?i)\b(january|february|march|april|may|june|july|august|september|october|november|december|"
                         r"januar|februar|marz|mai|juni|juli|oktober|dezember)\b")


def movie_query(raw: Any) -> Optional[dict]:
    """Search spec for a title that looks like a real (movie) title, else None."""
    b = body(raw)
    aq = T.adult_query(raw)
    if T.junk_query(aq) and junk_category(raw) not in ("junk_named_with_code",):
        return None
    if _EXT.search(b) or _TIMESTAMP.search(b) or _DATE_WORDS.search(b):
        return None
    if b.count(".") >= 3 and " " not in b:
        return None
    if re.search(r"(?i)webcam|chaturbate|stripchat|livechat|live chat|bongacams|camsoda|myfreecams|onlyfans", b):
        return None
    q = aq["q"]
    q = re.sub(r"^\[[^\]]*\]\s*", "", q).strip()
    q = re.sub(r"\s*\[[^\]]*\]\s*", " ", q).strip()
    words = [w for w in T.norm(q).split() if w.isalpha() and len(w) >= 2]
    if len(words) < 2 or len(T.norm(q)) < 6:
        return None
    if any(len(w) >= 7 and re.search(r"\d", w) and re.search(r"[a-z]", w) for w in T.norm(b).split()):
        return None
    return {"q": q[:150], "year": aq.get("year") or ""}


def pick_tmdb(spec: dict, data: Any) -> Optional[dict]:
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    scored = []
    for hit in rows:
        if not isinstance(hit, dict):
            continue
        pp = str(hit.get("poster_path") or "")
        if not re.fullmatch(r"/[A-Za-z0-9_\-]+\.(jpg|jpeg|png|webp)", pp):
            continue
        best = 0.0
        for t in (hit.get("title"), hit.get("original_title")):
            if t:
                best = max(best, T.similarity(spec["q"], t))
        y = str(spec.get("year") or "")
        hy = str(hit.get("release_date") or "")[:4]
        if y and hy.isdigit() and abs(int(y) - int(hy)) > 1:
            continue
        if best >= TMDB_THRESHOLD:
            scored.append((best, hit))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    bs, bh = scored[0]
    for s, other in scored[1:]:
        if bs - s <= 0.02 and other.get("id") != bh.get("id"):
            return None
    return dict(bh, _score=bs)


def tmdb_poster(hit: dict) -> str:
    pp = str(hit.get("poster_path") or "")
    return T.safe_url(TMDB_IMG + pp) if pp.startswith("/") else ""


# ---------------------------------------------------------------------------
# Performer lookup
# ---------------------------------------------------------------------------

def _alias_names(p: dict) -> list[str]:
    al = p.get("aliases") or []
    if isinstance(al, str):
        al = [al]
    out = []
    for a in al if isinstance(al, list) else []:
        if isinstance(a, str):
            out.append(a)
        elif isinstance(a, dict) and isinstance(a.get("name"), str):
            out.append(a["name"])
    return out


def _exact(rows: list, name: str) -> Optional[dict]:
    target = T.norm(name)
    found = []
    for p in rows:
        if not isinstance(p, dict):
            continue
        names = [p.get("name")] + _alias_names(p)
        if any(isinstance(n, str) and (T.norm(n) == target or T.compact(n) == T.compact(target)) for n in names):
            found.append(p)
    ids = {str(p.get("id") or p.get("_id") or id(p)) for p in found}
    return found[0] if len(ids) == 1 else None


class TmdbClient:
    def __init__(self, token: str, base: str = TMDB_BASE, min_interval: float = 0.3,
                 max_requests: int = DEFAULT_MAX_REQUESTS, budget_sec: float = DEFAULT_BUDGET_MIN * 60,
                 opener=None, sleep=time.sleep, clock=time.monotonic):
        self._token = token
        self.base = base.rstrip("/")
        self.min_interval = min_interval
        self.max_requests = max_requests
        self.calls = 0
        self._last = None
        self._sleep = sleep
        self._clock = clock
        self._deadline = clock() + budget_sec
        self._open = opener or urllib.request.urlopen
        self._consecutive = 0

    def left(self) -> int:
        return self.max_requests - self.calls

    def search_movie(self, q: str, year: str = "") -> Any:
        if self.calls >= self.max_requests:
            raise T.StopRun("cap")
        if self._clock() >= self._deadline:
            raise T.StopRun("budget")
        params = {"query": q, "include_adult": "true", "language": "de-DE", "page": "1"}
        if year:
            params["year"] = year
        url = self.base + "/search/movie?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json", "User-Agent": T.USER_AGENT}
        if len(self._token) > 60 or self._token.startswith("eyJ"):
            headers["Authorization"] = "Bearer " + self._token
        else:
            url += "&" + urllib.parse.urlencode({"api_key": self._token})
        for attempt in range(3):
            if self._last is not None:
                wait = self.min_interval - (self._clock() - self._last)
                if wait > 0:
                    self._sleep(wait)
            self._last = self._clock()
            self.calls += 1
            req = urllib.request.Request(url, headers=headers)
            try:
                with self._open(req, timeout=T.HTTP_TIMEOUT) as resp:
                    raw = resp.read()
                self._consecutive = 0
                return json.loads(raw.decode("utf-8")) if raw else {"results": []}
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    raise T.StopRun(f"HTTP {e.code} (TMDB)")
                if e.code == 429 and attempt < 2:
                    self._sleep(5.0)
                    continue
                if e.code == 404:
                    return {"results": []}
                return None
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                self._consecutive += 1
                if self._consecutive >= 5:
                    raise T.StopRun("5 Fehler in Folge (TMDB)")
                return None
        return None


def lookup_performer(name: str, tpdb, stash, photos: dict, now: datetime, now_iso: str) -> Optional[dict]:
    """Cached performer portrait. Returns {status, name, image, src} or None when not (yet) resolvable."""
    k = T.norm(name)
    c = photos.get(k)
    if isinstance(c, dict):
        days = PERFORMER_HIT_REFRESH_DAYS if c.get("status") == "hit" else PERFORMER_MISS_RETRY_DAYS
        if not T.is_expired(c.get("checkedAt"), now, days):
            return c
    res: dict[str, Any] = {"status": "miss", "checkedAt": now_iso}
    asked = False
    failed = False
    if tpdb is not None:
        data = tpdb.get("/performers", {"q": name})
        if data is None:
            failed = True
        else:
            asked = True
            hit = _exact(T._rows(data), name)
            img = T._img(hit, "face", "image", "thumbnail", "poster") if hit else ""
            if hit and img:
                res = {"status": "hit", "name": str(hit.get("name") or name)[:80], "image": img,
                       "src": "tpdb-performer", "checkedAt": now_iso}
    if res["status"] != "hit" and stash is not None:
        data = stash.graphql(STASH_PERFORMER_QUERY, {"t": name})
        if data is None:
            failed = True
        else:
            asked = True
            rows = ((data.get("data") or {}) if isinstance(data, dict) else {}).get("searchPerformer") or []
            hit = _exact(rows if isinstance(rows, list) else [], name)
            img = ""
            if hit:
                for im in hit.get("images") or []:
                    img = T.safe_url(im.get("url") if isinstance(im, dict) else im)
                    if img:
                        break
            if hit and img:
                res = {"status": "hit", "name": str(hit.get("name") or name)[:80], "image": img,
                       "src": "stashdb-performer", "checkedAt": now_iso}
    if res["status"] == "hit":
        photos[k] = res
        return res
    if failed or not asked:
        # keep an older cached answer if there is one; otherwise retry next run
        return c if isinstance(c, dict) and c.get("status") == "hit" else None
    photos[k] = res
    return res


# ---------------------------------------------------------------------------
# Title selection
# ---------------------------------------------------------------------------

def _fb(rec: dict, key: str) -> Optional[dict]:
    fb = rec.get("fallback") if isinstance(rec.get("fallback"), dict) else {}
    v = fb.get(key)
    return v if isinstance(v, dict) else None


def has_cover_fallback(rec: Any) -> bool:
    cf = rec.get("coverFallback") if isinstance(rec, dict) else None
    return isinstance(cf, dict) and cf.get("status") == "match" and bool(T.safe_url(cf.get("poster")))


def scene_done(rec: Any, need_stash: bool, need_fans: bool) -> bool:
    """A TPDB miss whose StashDB (and FansDB, if configured) fallback already ran."""
    if not isinstance(rec, dict) or rec.get("status") != "miss":
        return False
    if need_stash and not _fb(rec, "stashdb"):
        return False
    if need_fans and not _fb(rec, "fansdb"):
        return False
    return True


def _due(rec: dict, key: str, now: datetime) -> bool:
    st = _fb(rec, key)
    if not st:
        return True
    if int(st.get("v") or 0) < FALLBACK_VERSION:
        return True
    return T.is_expired(st.get("checkedAt"), now, FALLBACK_RETRY_DAYS)


def _mark_miss(rec: dict, key: str, now_iso: str) -> None:
    fb = dict(rec.get("fallback")) if isinstance(rec.get("fallback"), dict) else {}
    fb[key] = {"status": "miss", "checkedAt": now_iso, "v": FALLBACK_VERSION}
    rec["fallback"] = fb


def unique_titles(titles: dict) -> dict[str, tuple[int, str]]:
    best: dict[str, tuple[int, str]] = {}
    for key, name in titles.items():
        aq = T.adult_query(name)
        try:
            sid = int(str(key).rsplit(":", 1)[-1])
        except ValueError:
            sid = 0
        if aq["key"] not in best or sid > best[aq["key"]][0]:
            best[aq["key"]] = (sid, str(name))
    return best


def eligible(raw: str, rec: Any, need_stash: bool, need_fans: bool) -> bool:
    if isinstance(rec, dict) and rec.get("status") == "match":
        return False
    if T.junk_query(T.adult_query(raw)):
        return junk_category(raw) in NAMED_JUNK
    return scene_done(rec, need_stash, need_fans)


def _ensure_rec(cache_titles: dict, key: str, now_iso: str) -> dict:
    rec = cache_titles.get(key)
    if not isinstance(rec, dict):
        # junk titles are never asked by the scene sources; keep them a miss for those sources
        rec = {"status": "miss", "checkedAt": now_iso, "clean": T.CLEAN_VERSION, "junk": True}
        cache_titles[key] = rec
    return rec


# ---------------------------------------------------------------------------
# Passes
# ---------------------------------------------------------------------------

def run_performer_pass(cache: dict, titles: dict, tpdb, stash, now: datetime, now_iso: str,
                       need_stash: bool, need_fans: bool, stats: dict) -> None:
    photos = cache.setdefault("performerPhotos", {})
    vocab = known_performers(cache["titles"])
    sites = {T.norm(r.get("site")) for r in cache["titles"].values()
             if isinstance(r, dict) and r.get("status") == "match" and r.get("site")} - {""}
    todo = []
    for k, (sid, raw) in unique_titles(titles).items():
        rec = cache["titles"].get(k)
        if not eligible(raw, rec, need_stash, need_fans) or has_cover_fallback(rec):
            continue
        if isinstance(rec, dict) and not _due(rec, "performer", now):
            continue
        cands = performer_candidates(raw, vocab, sites)
        if not cands:
            continue
        todo.append((sid, k, raw, cands))
    todo.sort(key=lambda x: -x[0])
    stats["performerPending"] = len(todo)
    for _, k, raw, cands in todo:
        unresolved = False
        hit = None
        for c in cands:
            r = lookup_performer(c, tpdb, stash, photos, now, now_iso)
            if r is None:
                unresolved = True
                continue
            if r.get("status") == "hit" and T.safe_url(r.get("image")):
                hit = r
                break
        rec = _ensure_rec(cache["titles"], k, now_iso)
        stats["performerAsked"] += 1
        if hit:
            rec["coverFallback"] = {
                "status": "match", "source": hit["src"], "poster": hit["image"],
                "title": "", "performers": [{"name": hit.get("name") or "", "image": hit["image"]}],
                "checkedAt": now_iso,
            }
            stats["performerMatched"] += 1
        elif unresolved:
            stats["performerFailed"] += 1
        else:
            _mark_miss(rec, "performer", now_iso)
            stats["performerMissed"] += 1


def run_tmdb_pass(cache: dict, titles: dict, tmdb, now: datetime, now_iso: str,
                  need_stash: bool, need_fans: bool, stats: dict) -> None:
    todo = []
    for k, (sid, raw) in unique_titles(titles).items():
        rec = cache["titles"].get(k)
        if not eligible(raw, rec, need_stash, need_fans) or has_cover_fallback(rec):
            continue
        if isinstance(rec, dict) and not _due(rec, "tmdbAdult", now):
            continue
        spec = movie_query(raw)
        if not spec:
            continue
        todo.append((sid, k, spec))
    todo.sort(key=lambda x: -x[0])
    stats["tmdbPending"] = len(todo)
    for _, k, spec in todo:
        data = tmdb.search_movie(spec["q"], spec.get("year") or "")
        stats["tmdbAsked"] += 1
        if data is None:
            stats["tmdbFailed"] += 1
            continue
        hit = pick_tmdb(spec, data)
        # a year-filtered search can hide the right hit; retry once without the year
        if not hit and spec.get("year"):
            data2 = tmdb.search_movie(spec["q"], "")
            if data2 is not None:
                hit = pick_tmdb(spec, data2)
        rec = _ensure_rec(cache["titles"], k, now_iso)
        poster = tmdb_poster(hit) if hit else ""
        if hit and poster:
            year = str(hit.get("release_date") or "")[:4]
            rec["coverFallback"] = {
                "status": "match", "source": "tmdb-adult", "poster": poster,
                "title": str(hit.get("title") or "")[:200], "year": year if year.isdigit() else "",
                "overview": re.sub(r"\s+", " ", str(hit.get("overview") or "")).strip()[:T.OVERVIEW_MAX],
                "performers": [], "tmdbId": str(hit.get("id") or "")[:20],
                "score": round(float(hit.get("_score") or 0), 3), "checkedAt": now_iso,
            }
            bd = str(hit.get("backdrop_path") or "")
            if bd.startswith("/"):
                rec["coverFallback"]["background"] = T.safe_url("https://image.tmdb.org/t/p/w780" + bd)
            stats["tmdbMatched"] += 1
        else:
            _mark_miss(rec, "tmdbAdult", now_iso)
            stats["tmdbMissed"] += 1


def run_fallbacks(data_dir, cache: dict, titles: dict, now: datetime, now_iso: str, *,
                  production: bool, tpdb_scene_client=None, stash_scene_client=None, fans_scene_client=None,
                  perf_tpdb=None, perf_stash=None, tmdb=None,
                  perf_tpdb_token: Optional[str] = None, perf_stash_token: Optional[str] = None,
                  tmdb_token: Optional[str] = None) -> dict:
    stats = {k: 0 for k in ("performerPending", "performerAsked", "performerMatched", "performerMissed", "performerFailed",
                            "tmdbPending", "tmdbAsked", "tmdbMatched", "tmdbMissed", "tmdbFailed")}
    stats["stopped"] = ""
    max_requests = int(T.env_float("ADULT_FALLBACK_MAX_REQUESTS", DEFAULT_MAX_REQUESTS))
    budget_sec = T.env_float("ADULT_FALLBACK_BUDGET_MIN", DEFAULT_BUDGET_MIN) * 60
    interval = T.env_float("TPDB_MIN_INTERVAL_SEC", T.DEFAULT_MIN_INTERVAL)
    if production:
        if perf_tpdb is None and perf_tpdb_token is None:
            perf_tpdb_token = os.environ.get("TPDB_API_KEY", "")
        if perf_stash is None and perf_stash_token is None:
            perf_stash_token = os.environ.get("STASHDB_API_KEY", "")
        if tmdb is None and tmdb_token is None:
            tmdb_token = os.environ.get("TMDB_API_KEY", "")
    if perf_tpdb is None and (perf_tpdb_token or "").strip():
        perf_tpdb = T.TpdbClient(perf_tpdb_token.strip(), base=os.environ.get("TPDB_API_BASE", T.API_BASE).strip() or T.API_BASE,
                                 min_interval=interval, max_requests=max_requests, budget_sec=budget_sec)
    if perf_stash is None and (perf_stash_token or "").strip():
        import adult_stashdb as S
        perf_stash = S.StashdbClient(perf_stash_token.strip(), min_interval=interval,
                                     max_requests=max_requests, budget_sec=budget_sec)
    if tmdb is None and (tmdb_token or "").strip():
        tmdb = TmdbClient(tmdb_token.strip(), base=os.environ.get("TMDB_API_BASE", TMDB_BASE).strip() or TMDB_BASE,
                          max_requests=max_requests, budget_sec=budget_sec)
    need_stash = stash_scene_client is not None or bool((os.environ.get("STASHDB_API_KEY", "") if production else "").strip())
    need_fans = fans_scene_client is not None or bool((os.environ.get("FANSDB_API_KEY", "") if production else "").strip())
    cache.setdefault("performerPhotos", {})
    try:
        if perf_tpdb is not None or perf_stash is not None:
            run_performer_pass(cache, titles, perf_tpdb, perf_stash, now, now_iso, need_stash, need_fans, stats)
        else:
            log("Kein TPDB/StashDB-Schlüssel – Darsteller-Fallback übersprungen.")
    except T.StopRun as e:
        stats["stopped"] = str(e)
        log(f"Darsteller-Fallback beendet: {e}.")
    T.save_cache(data_dir, cache, now_iso)
    try:
        if tmdb is not None:
            run_tmdb_pass(cache, titles, tmdb, now, now_iso, need_stash, need_fans, stats)
        else:
            log("TMDB_API_KEY fehlt – TMDB-Adult-Fallback übersprungen.")
    except T.StopRun as e:
        stats["stopped"] = (stats["stopped"] + "; " if stats["stopped"] else "") + str(e)
        log(f"TMDB-Adult-Fallback beendet: {e}.")
    T.save_cache(data_dir, cache, now_iso)
    req = sum(c.calls for c in (perf_tpdb, perf_stash, tmdb) if c is not None)
    stats["requests"] = req
    log(f"Darsteller-Fallback: {stats['performerAsked']} Titel geprüft, {stats['performerMatched']} Treffer, "
        f"{stats['performerMissed']} ohne Treffer, {stats['performerFailed']} offen; "
        f"TMDB-Adult: {stats['tmdbAsked']} gefragt, {stats['tmdbMatched']} Treffer, {stats['tmdbMissed']} ohne Treffer; "
        f"{req} Anfragen, {len(cache.get('performerPhotos') or {})} Darsteller im Zwischenspeicher.")
    return stats
