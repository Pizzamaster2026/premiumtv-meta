#!/usr/bin/env python3
"""Client cache exporter. export() stays offline. In GitHub Actions the CLI
also refreshes the public Manager poster index. No TMDB or provider calls.

Three hash-partitioned maps: provider IDs, exact titles, compact TMDB entries.
Content-addressed chunks + last-written manifest prevent mixed generations.
Old chunks are retained for 35 days for offline clients/CDN manifests.
"""
from __future__ import annotations
import argparse, hashlib, sys, json, math, re, time, unicodedata
from pathlib import Path
from title import names_equivalent

def norm(s):
    s = str(s or '').lower().replace('ß', 'ss')
    s = ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+', ' ', s).strip()

def bucket(key, count):
    h = 5381
    for c in key:
        h = ((h * 33) ^ ord(c)) & 0xffffffff
    return str(h % count)

def number(x, maximum):
    try:
        n = float(x)
        return n if math.isfinite(n) and 0 <= n <= maximum else 0
    except (TypeError, ValueError):
        return 0

def image_path(s):
    return s if isinstance(s, str) and re.fullmatch(r'/[\w.-]+\.(?:jpg|jpeg|png|webp)', s) else ''

def compact(e):
    return dict(id=int(number(e.get('tmdbId'), 1000000000)),
                type='series' if e.get('type') == 'series' else 'movie',
                title=str(e.get('title') or '')[:200], original=str(e.get('originalTitle') or '')[:200],
                year=str(e.get('year') or '')[:4],
                genres=[str(g)[:50] for g in (e.get('genres') or []) if isinstance(g, str)][:5],
                va=number(e.get('voteAverage'), 10), vc=int(number(e.get('voteCount'), 100000000)),
                overview=str(e.get('overview') or '')[:1200], poster=image_path(e.get('posterPath')),
                backdrop=image_path(e.get('backdropPath')),
                runtime=number(e.get('runtime'), 2000),
                cast=[{'name': str(c.get('name') or '')[:80], 'id': int(number(c.get('id'), 1000000000)),
                       'photo': image_path(c.get('profilePath') or c.get('photo'))}
                      for c in (e.get('cast') or [])[:8] if isinstance(c, dict) and c.get('name')],
                directors=[{'name': str(c.get('name') or '')[:80], 'id': int(number(c.get('id'), 1000000000))}
                           for c in (e.get('directors') or [])[:4] if isinstance(c, dict) and c.get('name')])

def https_url(s):
    return s if isinstance(s, str) and re.fullmatch(r'https://[A-Za-z0-9.-]+/[^\s"\'<>]{1,480}', s) else ''

# Manager covers are confined to adult-titles.json. Never use an arbitrary
# remote URL or an ID without its matching source title. The Manager shortens
# q to 200 Java UTF-16 code units. Save only its digest in the fallback file.
COVER_ROOT = 'https://raw.githubusercontent.com/Pizzamaster2026/premiumtv-news/main/covers/'

def title_digest(name):
    if not isinstance(name, str) or not name.strip():
        return ''
    return hashlib.sha256(name.encode('utf-16-le', 'surrogatepass')[:400]).hexdigest()

def allowed_image(k, f):
    return (isinstance(k, str) and re.fullmatch(r'(premiumtv|one):(movie|series):[0-9]{1,20}', k)
            and isinstance(f, str) and re.fullmatch(k.replace(':', '_') + r'-[a-z0-9]{1,32}\.jpg', f))

def manager_index(raw):
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get('version') != 1 or not isinstance(doc.get('items'), dict):
        raise ValueError('invalid cover index')
    if len(doc['items']) > 2000:
        raise ValueError('oversized cover index')
    out = {}
    for k, v in doc['items'].items():
        if isinstance(v, dict) and allowed_image(k, v.get('file')) and title_digest(v.get('q')):
            out[k] = {'file': v['file'], 'titleHash': title_digest(v['q'])}
    return out

def refresh_manager_index(data_dir):
    """CLI only. No account data, provider calls, API keys or image downloads."""
    import urllib.request
    limit = 4 * 1024 * 1024
    for attempt in range(2):
        try:
            url = COVER_ROOT + 'index.json?t=' + str(time.time_ns())
            with urllib.request.urlopen(url, timeout=12) as reply:
                raw = reply.read(limit + 1)
            if len(raw) > limit:
                raise ValueError('oversized cover index')
            items = manager_index(raw)
        except (OSError, ValueError, RecursionError):
            if not attempt:
                time.sleep(1)
            continue
        out = data_dir / 'client-v1'
        out.mkdir(exist_ok=True)
        tmp = out / 'manager-covers.tmp'
        tmp.write_bytes(encode(items))
        tmp.replace(out / 'manager-covers.json')
        print('Manager cover index:', len(items))
        return
    print('::warning::Cover index unavailable. Keeping previous verified data.')

def manual_posters(data_dir, titles, out):
    try:
        own = json.loads((data_dir / 'client-v1' / 'manager-covers.json').read_bytes())
    except (OSError, ValueError):
        return
    if not isinstance(own, dict):
        return
    for k, v in own.items():
        name = titles.get(k)
        if (not isinstance(v, dict) or not allowed_image(k, v.get('file'))
                or not title_digest(name) or title_digest(name) != v.get('titleHash')):
            continue
        q = norm(name)[:200].strip()
        if not q:
            continue
        entry = out.setdefault(k, {'adult': True, 'q': q, 'src': 'manager',
                                   'title': '', 'overview': '', 'site': '', 'year': '',
                                   'performers': [], 'backdrop': ''})
        # Replace artwork only. Keep the rest of the matched adult metadata.
        entry.update(poster=COVER_ROOT + v['file'], manual=True, q=q)

FALLBACK_SOURCES = ('tpdb-performer', 'stashdb-performer', 'tmdb-adult')


def adult_items(data_dir: Path):
    """Only for the age-gated adult map. Manual posters also work without TPDB."""
    try:
        titles = json.loads((data_dir/'adult-titles.json').read_text()).get('items') or {}
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(titles, dict):
        return {}
    try:
        from adult_tpdb import adult_query
        cache = json.loads((data_dir/'adult-tpdb.json').read_text()).get('titles') or {}
    except (OSError, ValueError, AttributeError, ImportError):
        cache = {}
    out = {}
    for key, name in (titles.items() if isinstance(cache, dict) and cache else ()):
        if not re.fullmatch(r'(premiumtv|one):(movie|series):[0-9]+', str(key)):
            continue
        aq = adult_query(name)
        r = cache.get(aq['key'])
        fb_src = ''
        if isinstance(r, dict) and r.get('status') != 'match':
            # Performer-photo / TMDB-adult fallback cover stored next to a scene miss.
            cf = r.get('coverFallback')
            if isinstance(cf, dict) and cf.get('status') == 'match' and cf.get('source') in FALLBACK_SOURCES:
                r, fb_src = cf, cf['source']
        if not isinstance(r, dict) or (r.get('status') != 'match' and not fb_src) or not https_url(r.get('poster')):
            continue
        src = fb_src or ('scene' if r.get('source') in ('scene', 'stashdb-scene', 'fansdb-scene') else 'movie')
        out[key] = {'adult': True, 'q': aq['key'], 'src': src,
                    'title': str(r.get('title') or '')[:200], 'site': str(r.get('site') or '')[:80],
                    'year': str(r.get('year') or '')[:4] if str(r.get('year') or '')[:4].isdigit() else '',
                    'poster': https_url(r.get('poster')), 'backdrop': https_url(r.get('background')),
                    'overview': str(r.get('overview') or '')[:600],
                    'performers': [{'name': str(p.get('name') or '')[:80], 'photo': https_url(p.get('image'))}
                                   for p in (r.get('performers') or [])[:6] if isinstance(p, dict) and p.get('name')]}
    manual_posters(data_dir, titles, out)
    return out


def people_prefix(n, nletters=3):
    """Three-letter bucket so full-cast index chunks stay under 2 MiB.
    A two-letter player query loads every bucket whose key starts with those letters."""
    letters = ''.join(ch for ch in str(n or '') if 'a' <= ch <= 'z')
    if not letters:
        return '0' * nletters
    if len(letters) >= nletters:
        return letters[:nletters]
    return (letters + ('x' * nletters))[:nletters]

def pack_person(rec):
    out = {'n': rec['n']}
    if rec.get('id'):
        out['i'] = rec['id']
    if rec.get('p'):
        out['p'] = rec['p']
    if rec.get('m'):
        out['m'] = rec['m']
    if rec.get('s'):
        out['s'] = rec['s']
    if rec.get('d'):
        out['d'] = rec['d']
    if rec.get('ds'):
        out['ds'] = rec['ds']
    return out

def people_groups(entries):
    """Invert TMDB credits: normalized person name -> compact title-id lists.
    Full records live in the prefix bucket of the whole name. The last-name
    bucket holds a compact list {l:[...]} so a search for 'Sandler' still works."""
    people = {}
    def rec(name, pid, photo):
        k = norm(name)
        if not k or len(k) < 2:
            return None
        r = people.get(k)
        if not r:
            r = {'n': str(name).strip()[:80], 'id': int(pid or 0), 'p': image_path(photo) if photo else '',
                 'm': [], 's': [], 'd': [], 'ds': []}
            people[k] = r
        else:
            if pid and not r['id']:
                r['id'] = int(pid)
            if photo and not r['p']:
                r['p'] = image_path(photo)
        return r
    def add(lst, tid):
        if tid and tid not in lst:
            lst.append(tid)
    for e in entries.values():
        if not isinstance(e, dict):
            continue
        typ = 's' if e.get('type') == 'series' else 'm'
        try:
            tid = int(e.get('tmdbId') or e.get('id') or 0)
        except (TypeError, ValueError):
            tid = 0
        if not tid:
            continue
        for c in list(e.get('cast') or []) + list(e.get('castExtra') or e.get('cx') or []):
            if not isinstance(c, dict) or not c.get('name'):
                continue
            r = rec(c['name'], c.get('id'), c.get('profilePath') or c.get('photo'))
            if r:
                add(r['s' if typ == 's' else 'm'], tid)
        for c in e.get('directors') or []:
            if not isinstance(c, dict) or not c.get('name'):
                continue
            r = rec(c['name'], c.get('id'), None)
            if r:
                add(r['ds' if typ == 's' else 'd'], tid)
    groups = {}
    for k, r in people.items():
        packed = pack_person(r)
        groups.setdefault(people_prefix(k), {})[k] = packed
        parts = k.split()
        if len(parts) >= 2:
            last = parts[-1]
            if len(last) >= 2:
                b = people_prefix(last)
                bucket_items = groups.setdefault(b, {})
                slot = bucket_items.get(last)
                # Compact last-name list instead of copying every full record into the bucket.
                # If "sandler" is itself a person record, hang the list on that object.
                if slot is None:
                    bucket_items[last] = {'l': [k]}
                elif isinstance(slot, dict):
                    lst = slot.setdefault('l', [])
                    if k not in lst:
                        lst.append(k)
    return groups, len(people)

def split_oversized_people(groups, max_bytes=2 * 1024 * 1024):
    """If a 3-letter bucket still exceeds 2 MiB, split it to 4 letters."""
    out = {}
    for b, values in groups.items():
        raw = encode({'version': 1, 'items': values})
        if len(raw) <= max_bytes:
            out[b] = values
            continue
        sub = {}
        for k, v in values.items():
            letters = ''.join(ch for ch in str(k or '') if 'a' <= ch <= 'z')
            nb = (letters + 'xxxx')[:max(4, len(str(b)) + 1)]
            sub.setdefault(nb, {})[k] = v
        for nb, items in sub.items():
            raw2 = encode({'version': 1, 'items': items})
            if len(raw2) > max_bytes:
                raise ValueError(f'People chunk {nb} exceeds 2 MiB after split')
            out[nb] = items
    return out

def write_chunks(kind, groups, out, keep, listing='full'):
    """listing='full' keeps bytes+sha256 (id/title/meta/adult).
    listing='file' stores only {file} so thousands of people prefix3
    buckets do not blow the manifest (0.2.20 reads only info.file)."""
    paths = {}
    for b, values in groups.items():
        raw = encode({'version': 1, 'items': values})
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError('Client chunk exceeds 2 MiB')
        digest = hashlib.sha256(raw).hexdigest()
        name = f'{kind}-{b}-{digest[:16]}.json'
        dest = out / name
        if not dest.exists():
            dest.write_bytes(raw)
        keep.add(name)
        if listing == 'file':
            paths[str(b)] = {'file': name}
        else:
            paths[str(b)] = {'file': name, 'bytes': len(raw), 'sha256': digest}
    return paths

def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()

def export(data_dir: Path):
    index = json.loads((data_dir/'index.json').read_text())
    entries = {}
    files = list((index.get('shards') or {}).values()) or [index.get('metaFile')]
    for f in files:
        if not f or not re.fullmatch(r'data/meta(?:-[a-z0-9]+)?\.json', f):
            raise ValueError('Unexpected input chunk path')
        entries.update(json.loads((data_dir/Path(f).name).read_text()).get('entries', {}))
    metas = {k: compact(e) for k,e in entries.items() if isinstance(e, dict)}
    metas = {k:e for k,e in metas.items() if e['id'] and e['title']}
    ids = {k:v for k,v in index.get('byId', {}).items()
           if re.fullmatch(r'(premiumtv|one):(movie|series):[0-9]+', k) and v in metas}
    titles = {}
    rejected = 0
    for k, v in index.get('byTitle', {}).items():
        parts = k.split('|')
        if len(parts) != 3 or v not in metas:
            continue
        typ, q, year = parts
        e = metas[v]
        # Re-audit legacy aliases. Do not publish an old first-result guess.
        if typ != e['type'] or not any(names_equivalent(q, t) for t in (e['title'], e['original'])):
            rejected += 1
            continue
        if year and (not year.isdigit() or not e['year'].isdigit() or abs(int(year)-int(e['year'])) > 1):
            rejected += 1
            continue
        for t in (q, e['title'], e['original']):
            n = norm(t)
            if n:
                key = typ + '|' + n
                titles.setdefault(key, {})[v] = e['year']
    # No bare-ID trust: clients must compare the current line title/year/explicit
    # TMDB ID before using any entry reached through the provider-ID map.
    adult = adult_items(data_dir)
    maps = {'id': (ids, 256), 'title': (titles, 256), 'meta': (metas, 1024)}
    if adult:
        maps['adult'] = (adult, 64)
    out = data_dir/'client-v1'; out.mkdir(exist_ok=True)
    manifest = {'version':1, 'generatedAt':index.get('generatedAt'), 'maps':{},
                'counts': {'ids':len(ids), 'titles':len(titles), 'entries':len(metas), 'rejectedAliases':rejected,
                           'adult':len(adult), 'people': 0}}
    keep = set()
    people, n_people = people_groups(entries)
    manifest['counts']['people'] = n_people
    for kind, (mapping, count) in maps.items():
        groups = {}
        for k,v in mapping.items():
            groups.setdefault(bucket(k,count), {})[k] = v
        paths = write_chunks(kind, groups, out, keep)
        manifest['maps'][kind] = {'count':count,'chunks':paths}
    if people:
        people = split_oversized_people(people)
        # Full hashes live in people-index.json (not read by player 0.2.20).
        # The main manifest only keeps {file} per prefix, which 0.2.20 already understands.
        full_paths = write_chunks('people', people, out, keep, listing='full')
        compact_paths = {b: {'file': v['file']} for b, v in full_paths.items()}
        index_name = 'people-index.json'
        index_body = encode({'version': 1, 'scheme': 'prefix3', 'chunks': full_paths})
        if len(index_body) > 2 * 1024 * 1024:
            raise ValueError('People index too large')
        tmpi = out / 'people-index.tmp'
        tmpi.write_bytes(index_body)
        tmpi.replace(out / index_name)
        manifest['maps']['people'] = {
            'count': len(compact_paths),
            'scheme': 'prefix3',
            'index': index_name,
            'chunks': compact_paths,
        }
    # 0.2.20 fetches manifest.json with no size cap and already loads 2 MiB people
    # chunks. A 512 KiB cap is too small once prefix3 lists ~6700 people buckets
    # (~1118 KiB with hashes, ~539 KiB with {file} only; both grow with backfill).
    raw = encode(manifest)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError('Manifest too large')
    tmp = out/'manifest.tmp'; tmp.write_bytes(raw); tmp.replace(out/'manifest.json')
    # Persist timestamps: Git checkouts reset filesystem modification times.
    retention_path = out/'retention.json'
    retention = json.loads(retention_path.read_text()) if retention_path.exists() else {}
    now = time.time()
    tracked = {}
    for p in out.glob('*.json'):
        if not re.fullmatch(r'(id|title|meta|adult|people)-[a-z0-9]+-[a-f0-9]{16}\.json', p.name):
            continue
        last_used = now if p.name in keep else retention.get(p.name, now)
        keep_days = 7 if p.name.startswith('people-') else 35
        if p.name not in keep and last_used < now-keep_days*86400:
            p.unlink()
        else:
            tracked[p.name] = last_used
    tmp = out/'retention.tmp'; tmp.write_bytes(encode(tracked)); tmp.replace(retention_path)
    return manifest

if __name__ == '__main__':
    p = argparse.ArgumentParser(); p.add_argument('--data-dir', type=Path, default=Path('data'))
    import os
    p.add_argument('--refresh-manager-covers', action='store_true')
    args = p.parse_args()
    if args.refresh_manager_covers or (os.getenv('GITHUB_ACTIONS') == 'true' and
            os.getenv('GITHUB_REPOSITORY', '').lower() == 'pizzamaster2026/premiumtv-meta'):
        refresh_manager_index(args.data_dir)
    result = export(args.data_dir)
    print(json.dumps(result['counts']))
    # Recent covers feed for the Manager ("Neu gefunden"). Never breaks the export.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import recent_covers
        feed = recent_covers.build(args.data_dir)
        print('recent covers:', json.dumps(feed['counts']))
    except Exception as exc:  # keep the customer cache publish independent
        print('::warning::recent-covers.json not updated:', type(exc).__name__, exc)
