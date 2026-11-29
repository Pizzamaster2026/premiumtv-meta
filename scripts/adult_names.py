"""Better search variants for adult catalogue names (pure text, no network, no secrets).

adult_tpdb.adult_query() keeps its old, stable cleaning: its `key` is the cache key and the
export key, so it must not change. This module only builds EXTRA search specs from the raw
name for titles the first pass could not find:

  dated      "SITE - 2012.09.14 - performer names"  -> site + exact release date
  clean      quality/codec/language tags, studio-catalogue noise, scene/part numbers,
             trailing dates and years removed; "_" / "." / "-" separators turned into spaces
  perf-title "Performer - Title": title alone (performers must be credited on the hit) and
             "Performer Title" as one free-text search (performers stripped before comparing)
  site       "KnownSite Performer Title": site must match the hit
  camel      "DoubleKrossed 2" -> "Double Krossed 2"

A spec is a plain dict with the same fields as an adult_query() result, plus optional
`plan` ((kind, term) pairs), `perf`, `perfs`, `site`, `both`, `label`. Accepting a hit is
NOT decided here: adult_tpdb.score_hit() stays strict (title similarity >= 0.9, numbers must
agree, year check, site/performer check, no ties).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable, Optional

CLEAN_VERSION = 2   # bump when this module learns something new: misses are retried once
MAX_VARIANTS = 3

_ZERO_WIDTH = re.compile(r"[\u200b\u00a0]")
_XXX_PREFIX = re.compile(r"^\s*\(\s*XXX\s*-?\s*\)\s*", re.I)
_BRACKET = re.compile(r"\[([^\]]*)\]")
_PAREN = re.compile(r"\(([^()]*)\)")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_CATEGORY_TAGS = frozenset(
    "straight lesbo lesbian gay solo trans shemale bts behindthescene behindthescenes x xxx porn bi bisexual".split())
# Everything from the first of these tokens on is release junk ("... 1080p HEVC x265 PRT").
_CUT_TOKEN = re.compile(
    r"(?:\d{3,4}[pi]|x26[45]|h26[45]|hevc|avc|mp4|mkv|avi|wmv|m4v|webrip|web-?dl|dvdrip|bdrip|hdrip|bluray|remux)", re.I)
_QUALITY_ANY = re.compile(r"(?:\d{3,4}[pi]|4k|2k|uhd|fhd|fullhd|hd|sd|rq|hq|lq)", re.I)
_QUALITY_MID = frozenset({"hd", "fhd", "uhd", "fullhd"})
_EDGE_NOISE = frozenset({"xxx", "4k", "2k", "uhd", "fhd", "fullhd", "hd", "sd", "rq", "hq", "lq", "full",
                         "complete", "fullcomplete", "fullmovie", "uncut", "uncensored", "original"})
_LANG_TAIL = frozenset({"en", "de", "ger", "eng", "german", "deutsch", "multi", "fr", "es", "it"})
_PHRASE_TAIL = re.compile(
    r"[\s\-–:,.]+(?:full\s+(?:movie|scene|video|version|length)|no\s+original|complete\s+(?:movie|scene))\s*$", re.I)
_SCENE_CUT = re.compile(r"\s+(?:scene|szene|sc)\s*\.?\s*\d+\b.*$", re.I)
_PART_TAIL = re.compile(r"[\s\-–:,.…]+(?:part|pt|teil|cd|disc|disk)\s*\.?\s*\d+\s*$", re.I)
_TRAIL_DATE = re.compile(r"[\s\-–:,]+(?:\d{1,2}[.\-/]\d{1,2}[.\-/](?:\d{2}|\d{4})|\d{4}[.\-/]\d{2}[.\-/]\d{2})\s*$")
_LEAD_DATE = re.compile(r"^(?:\d{2}[ .]\d{2}[ .]\d{2}|(?:19|20)\d{2}[ .\-]\d{2}[ .\-]\d{2})\s+(?=\S)")
_TRAIL_ELLIPSIS = re.compile(r"\s*(?:…|\.{3,})\s*$")
_EDGE_SEP = re.compile(r"^[\s\-–:|,.]+|[\s\-–:|,.]+$")
_SPACES = re.compile(r"\s{2,}")
_SPLIT = re.compile(r"^(.{2,80}?)\s+[-–]\s+(.{2,})$")
_DATE_A = re.compile(
    r"^(?P<site>.{2,60}?)[\s.\-–]+(?P<y>(?:19|20)\d{2})[ .\-](?P<m>0[1-9]|1[0-2])[ .\-](?P<d>0[1-9]|[12]\d|3[01])"
    r"(?:[\s.\-–]+(?P<rest>.*))?$")
_DATE_B = re.compile(
    r"^(?P<site>[A-Za-z0-9]{3,40})[ .](?P<y>\d{2})[ .](?P<m>0[1-9]|1[0-2])[ .](?P<d>0[1-9]|[12]\d|3[01])"
    r"[ .\-–]+(?P<rest>.+)$")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def norm(s: Any) -> str:
    s = str(s or "").lower().replace("ß", "ss")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def compact(s: Any) -> str:
    return norm(s).replace(" ", "")


def _tidy(s: str) -> str:
    return _SPACES.sub(" ", _EDGE_SEP.sub("", s)).strip()


def _separators(s: str) -> str:
    s = s.replace("_", " ")
    if s.count(".") >= 2 and s.count(" ") <= 2:           # release name: Site.Name.24.08.19.Some.Title
        s = s.replace(".", " ")
    # slug tokens "tiffany-an-indecent-story": two or more hyphens inside one token
    return re.sub(r"\S+", lambda m: m.group(0).replace("-", " ") if m.group(0).count("-") >= 2 else m.group(0), s)


def prep(name: Any) -> dict:
    """Raw catalogue name -> {text, year, studio}. Never raises, never returns None."""
    s = _ZERO_WIDTH.sub(" ", str(name or ""))
    s = _XXX_PREFIX.sub("", s, count=1)
    year, studio = "", ""

    def bracket(m: re.Match) -> str:
        nonlocal year, studio
        tag = m.group(1).strip()
        k = re.sub(r"[^a-z0-9]", "", tag.lower())
        if _YEAR.fullmatch(tag):
            year = year or tag
        elif k and k not in _CATEGORY_TAGS and not _QUALITY_ANY.fullmatch(k):
            studio = studio or tag
        return " "

    s = _BRACKET.sub(bracket, s)

    def paren(m: re.Match) -> str:
        nonlocal year
        inner = m.group(1).strip()
        if _YEAR.fullmatch(inner):
            year = year or inner
            return " "
        toks = re.split(r"[\s,/+-]+", inner.lower())
        if inner and all(t in _EDGE_NOISE or _QUALITY_ANY.fullmatch(t) or _LANG_TAIL.__contains__(t) for t in toks if t):
            return " "
        return m.group(0)

    s = _PAREN.sub(paren, s)
    s = _separators(s)
    s = _tidy(s)
    # cut everything after the first resolution/codec/container token
    toks = s.split(" ")
    cut = False
    for i, t in enumerate(toks):
        if i >= 1 and _CUT_TOKEN.fullmatch(t):
            toks, cut = toks[:i], True
            break
    s = " ".join(toks)
    return {"text": _tidy(s), "year": year, "studio": studio, "cut": cut}


def _edge_noise(s: str, cut: bool) -> str:
    toks = s.split(" ")
    toks = [t for t in toks if t.lower() not in _QUALITY_MID or len(toks) <= 2]
    changed = True
    while changed and toks:
        changed = False
        if len(toks) > 1 and toks[0].lower() in _EDGE_NOISE:
            toks.pop(0)
            changed = True
        if len(toks) > 1:
            last = toks[-1].lower()
            if last in _EDGE_NOISE or (cut and last in _LANG_TAIL):
                toks.pop()
                changed = True
    return " ".join(toks)


def clean_text(name: Any) -> dict:
    """Aggressive cleaning: {text, year, studio, date?}. `text` may equal the first-pass query."""
    p = prep(name)
    s, year = p["text"], p["year"]
    d = dated(_edge_noise(s, p["cut"]))
    if d:
        p["dated"] = d
    s = _TRAIL_ELLIPSIS.sub("", s)
    if not d:
        t = _LEAD_DATE.sub("", s, count=1)  # "17.10.11.juan.innocent..." (no site): the date is not the title
        s = t if len(t.strip()) >= 3 else s
    # scene / part markers and trailing dates (German dd.mm.yy) are not part of the title
    t = _SCENE_CUT.sub("", s, count=1)
    if len(t.strip()) >= 3:
        s = t
    for _ in range(2):
        s = _TRAIL_ELLIPSIS.sub("", _PHRASE_TAIL.sub("", s))
        t = _PART_TAIL.sub("", s)
        s = t if len(t.strip()) >= 3 else s
        t = _TRAIL_DATE.sub("", s)
        s = t if len(t.strip()) >= 3 else s
    s = _tidy(s)
    # bare trailing year ("... Brazil 2024"), only when something else is left
    m = re.search(r"[\s\-–]+((?:19|20)\d{2})$", s)
    if m and len(s[:m.start()].strip()) >= 3:
        year = year or m.group(1)
        s = s[:m.start()]
    s = _edge_noise(_tidy(s), p["cut"])
    p["text"], p["year"] = _tidy(s), year
    return p


def dated(text: str) -> Optional[dict]:
    """'SITE - 2012.09.14 - rest' or 'site yy mm dd rest' -> {site, date, rest}, else None."""
    m = _DATE_A.match(text)
    if m:
        site, rest = m.group("site").strip(), (m.group("rest") or "").strip()
        date = f"{m.group('y')}-{m.group('m')}-{m.group('d')}"
    else:
        m = _DATE_B.match(text)
        if not m:
            return None
        site, rest = m.group("site"), m.group("rest").strip()
        date = f"20{m.group('y')}-{m.group('m')}-{m.group('d')}"
    stripped = re.sub(r"^\d+", "", site)
    if len(compact(stripped)) >= 3:
        site = stripped
    if len(compact(site)) < 3:
        return None
    return {"site": site.strip(), "date": date, "rest": rest}


def split_camel(text: str) -> str:
    return " ".join(_CAMEL.sub(" ", t) if len(t) >= 6 else t for t in text.split(" "))


def _spec(text: str, year: str, **extra: Any) -> dict:
    left, right = "", text
    m = _SPLIT.match(text)
    if m:
        left, right = m.group(1).strip(), m.group(2).strip()
    out = {"q": text, "year": year, "left": left, "right": right, "date": ""}
    out.update(extra)
    return out


def known_site_set(sites: Iterable[Any]) -> frozenset:
    return frozenset(c for c in (compact(s) for s in sites) if len(c) >= 4)


def _site_prefix(text: str, known: frozenset) -> tuple[str, str]:
    toks = text.split(" ")
    for n in (3, 2, 1):
        if len(toks) > n and compact(" ".join(toks[:n])) in known:
            rest = " ".join(toks[n:]).strip()
            if len(compact(rest)) >= 8 and len(rest.split()) >= 3:
                return " ".join(toks[:n]), rest
    return "", ""


def variants(name: Any, known_sites: frozenset = frozenset()) -> list[dict]:
    """Extra search specs (best first, at most MAX_VARIANTS), not yet deduplicated against the
    first-pass plan (adult_tpdb does that, per request)."""
    try:
        p = clean_text(name)
    except Exception:  # pure text code; still never break the nightly run
        return []
    text, year = p["text"], p["year"]
    if len(compact(text)) < 3:
        return []
    out: list[dict] = []
    d = p.get("dated")
    if d:
        site_term = re.sub(r"\s+", "", d["site"])
        rest_term = ".".join(d["rest"].split())
        yy = d["date"][2:4] + "." + d["date"][5:7] + "." + d["date"][8:10]
        term = f"{site_term}.{yy}" + (f".{rest_term}" if rest_term else "")
        out.append({"q": text, "year": "", "left": d["site"], "right": d["rest"], "date": d["date"],
                    "plan": [("scene", term)], "label": "dated"})
    else:
        base = _spec(text, year, label="clean")
        out.append(base)
        if base["left"]:
            # "Performer - Title": title alone (performers must be credited), and "Performer Title".
            if len(base["right"].split()) >= 3 or len(compact(base["right"])) >= 12:
                out.append(_spec(text, year, plan=[("scene", base["right"])], label="perf-title"))
            joined = f"{base['left']} {base['right']}"
            out.append({"q": joined, "year": year, "left": "", "right": joined, "date": "", "perf": True,
                        "perfs": base["left"], "plan": [("scene", joined)], "both": True, "label": "perf-pair"})
        else:
            site, rest = _site_prefix(text, known_sites)
            if site:
                out.append({"q": rest, "year": year, "left": "", "right": rest, "date": "", "perf": True,
                            "site": site, "plan": [("scene", rest)], "both": True, "label": "site"})
        camel = split_camel(text)
        if camel != text and len(text.split()) <= 3:   # longer names are studio + performer, not one title
            out.append(_spec(camel, year, label="camel"))
    res, seen = [], set()
    for v in out:
        k = (norm(v["q"]), norm(v["left"]), v["date"], bool(v.get("perf")), norm(v.get("site", "")),
             tuple(v.get("plan") or ()))
        if k in seen:
            continue
        seen.add(k)
        res.append(v)
    return res[:MAX_VARIANTS]
