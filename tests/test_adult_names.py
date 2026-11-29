"""Adult name cleaning + search variants + one-time retry: offline, mocked HTTP only."""
import json, sys, tempfile, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adult_names as N  # noqa: E402
import adult_tpdb as A  # noqa: E402
import adult_stashdb as S  # noqa: E402
from test_adult_tpdb import FakeApi, client, scene, write_titles, NOW, CDN, FAKE_TOKEN  # noqa: E402
import test_adult_stashdb as TS  # noqa: E402

OLD = '2026-11-01T00:00:00Z'   # an earlier run: before the better cleaning (no "clean" marker)


def spec(name, label, sites=frozenset()):
    return next((v for v in N.variants(name, sites) if v['label'] == label), None)


def terms(name, sites=frozenset()):
    return [(v['label'], v['q']) for v in N.variants(name, sites)]


class CleaningTest(unittest.TestCase):
    def test_quality_codec_language_studio_and_container_tags(self):
        self.assertEqual(spec('(XXX-) 4K_UHD_Living_Her_Best_Life', 'clean')['q'], 'Living Her Best Life')
        self.assertEqual(spec('(XXX-) Mofos HD jenna foxx and friends', 'clean')['q'], 'Mofos jenna foxx and friends')
        self.assertEqual(spec('(XXX-) ClubSeventeen 91367_1080p_fullcomplete', 'clean')['q'], 'ClubSeventeen 91367')
        self.assertEqual(spec('(XXX-) Dorcel.Club.tiffany-an-indecent-story-en-1080p_full_mp4', 'clean')['q'],
                         'Dorcel Club tiffany an indecent story')
        self.assertEqual(spec('(XXX-) OnlyFans - Dani Daniels - Hot Tub Poolside Sex Tape 1080p rq', 'clean')['right'],
                         'Dani Daniels - Hot Tub Poolside Sex Tape')
        self.assertEqual(spec('(XXX-) Some Title (XXX) HD x265', 'clean')['q'], 'Some Title')

    def test_xxx_inside_a_title_is_kept(self):
        self.assertEqual(spec('(XXX-) Scooby Doo A XXX Parody Scene 6. Bobbi Starr, BO, Chad Alva', 'clean')['q'],
                         'Scooby Doo A XXX Parody')

    def test_scene_part_year_and_german_dates(self):
        self.assertEqual(spec("(XXX-) Bree's College Daze 2 Scene 4. BO, Danny Mountain", 'clean')['q'], "Bree's College Daze 2")
        self.assertEqual(spec('(XXX-) cum-guzzlers-2-scene1', 'clean')['q'], 'cum guzzlers 2')
        self.assertEqual(spec('(XXX-) Ariana Marie The Perfect Applicant Part 2', 'clean')['q'], 'Ariana Marie The Perfect Applicant')
        self.assertEqual(spec('(XXX-) Mia_Adler - Die Lehrstunde Teil 1', 'clean')['q'], 'Mia Adler - Die Lehrstunde')
        s = spec('(XXX-) Fitness-Maus - Die nuttigste von allen 07.02.18', 'clean')
        self.assertEqual((s['left'], s['right']), ('Fitness-Maus', 'Die nuttigste von allen'))
        s = spec('(XXX-) Jessica Azul AND Jasminy Villar - After Party For Carnaval Brazil - 2024', 'clean')
        self.assertEqual((s['right'], s['year']), ('After Party For Carnaval Brazil', '2024'))
        s = spec('(XXX-) [Straight][Adam&Eve]DoubleKrossed_2[2008]', 'clean')
        self.assertEqual((s['q'], s['year']), ('DoubleKrossed 2', '2008'))
        self.assertEqual(spec('(XXX-) [Straight][Adam&Eve]DoubleKrossed_2[2008]', 'camel')['q'], 'Double Krossed 2')
        self.assertEqual(spec('(XXX-) 17.10.11.juan.innocent.anal.virgin', 'clean')['q'], 'juan innocent anal virgin')

    def test_release_names_with_site_and_date(self):
        d = spec('(XXX-) NUBILEFILMS - 2012.09.14 - celeste.star.elle.alexandra.and.malena.morgan.wake.with.me', 'dated')
        self.assertEqual((d['left'], d['date']), ('NUBILEFILMS', '2012-09-14'))
        self.assertEqual(d['plan'], [('scene', 'NUBILEFILMS.12.09.14.celeste.star.elle.alexandra.and.malena.morgan.wake.with.me')])
        d = spec('(XXX-) NebraskaCoeds.24.08.19.Ellah.XXX.1080p.HEVC.x265.PRT', 'dated')
        self.assertEqual((d['left'], d['date'], d['right']), ('NebraskaCoeds', '2024-08-19', 'Ellah'))
        d = spec('(XXX-) 0010cristiannlive 18 01 17 vicky vette summer luvin', 'dated')
        self.assertEqual((d['left'], d['date']), ('cristiannlive', '2018-01-17'))

    def test_performer_dash_title_variants(self):
        v = terms('(XXX-) Milla Vincent - Teen College Girl Fucks The Neighbour')
        self.assertIn(('perf-title', 'Milla Vincent - Teen College Girl Fucks The Neighbour'), v)
        self.assertIn(('perf-pair', 'Milla Vincent Teen College Girl Fucks The Neighbour'), v)
        pt = spec('(XXX-) Milla Vincent - Teen College Girl Fucks The Neighbour', 'perf-title')
        self.assertEqual(pt['plan'], [('scene', 'Teen College Girl Fucks The Neighbour')])
        # a one-word "title" is no title search on its own, only the joined one remains
        v = terms('(XXX-) Ivana Sugar - Squirting')
        self.assertNotIn('perf-title', [x[0] for x in v])

    def test_site_prefix_needs_a_known_site(self):
        name = "(XXX-) NewGirlPOV Blair Williams Blair's First Hardcore Video"
        self.assertIsNone(spec(name, 'site'))
        s = spec(name, 'site', N.known_site_set(['New Girl POV']))
        self.assertEqual((s['site'], s['q']), ('NewGirlPOV', "Blair Williams Blair's First Hardcore Video"))

    def test_junk_and_never_crash(self):
        for n in ('', None, '(XXX-)', '(XXX-) 4K', 123, '(XXX-) ' + 'x' * 5000):
            self.assertIsInstance(N.variants(n), list)
        self.assertLessEqual(len(N.variants('(XXX-) A B - C D E F G 1080p')), N.MAX_VARIANTS)


class StrictAcceptanceTest(unittest.TestCase):
    def hit(self, title, site='Some Site', performers=(), date='2024-05-01'):
        return scene(1, title, site, date=date, performers=[{'name': n, 'parent': {'name': n}} for n in performers])

    def accept(self, name, hit, label=None, kind='scene', sites=frozenset()):
        specs = N.variants(name, sites)
        if label:
            specs = [s for s in specs if s['label'] == label]
        self.assertTrue(specs, f'no {label} variant')
        return any(A.score_hit(s, hit, kind) >= A.THRESHOLD for s in specs)

    def test_performer_plus_title_needs_credited_performer_and_same_title(self):
        name = '(XXX-) Milla Vincent - Teen College Girl Fucks The Neighbour'
        good = self.hit('Teen College Girl Fucks The Neighbour', performers=['Milla Vincent'])
        self.assertTrue(self.accept(name, good, 'perf-pair'))
        self.assertTrue(self.accept(name, good, 'perf-title'))
        # right title but another performer: no cover
        self.assertFalse(self.accept(name, self.hit('Teen College Girl Fucks The Neighbour', performers=['Someone Else']), 'perf-pair'))
        self.assertFalse(self.accept(name, self.hit('Teen College Girl Fucks The Neighbour', performers=['Someone Else']), 'perf-title'))
        # right performer, different title
        self.assertFalse(self.accept(name, self.hit('Another Story Entirely', performers=['Milla Vincent'])))

    def test_numbers_must_agree(self):
        self.assertLess(A.similarity('After School Anal 9', 'After School Anal'), A.THRESHOLD)
        self.assertLess(A.similarity('Orgasmus 4', 'Orgasmus 5'), A.THRESHOLD)
        self.assertLess(A.similarity('Bree College Daze 2', 'Bree College Daze 3'), A.THRESHOLD)
        self.assertEqual(A.similarity('Deeper9', 'Deeper 9'), 1.0)
        self.assertGreaterEqual(A.similarity("Daddy's Anal Cutie 2", "Daddy's Anal Cutie #02"), A.THRESHOLD)
        # a different word (month, her/his) is another title; a plural is not
        self.assertLess(A.similarity('Amazing Cumshot Compilation November', 'Amazing cumshot compilation September'), A.THRESHOLD)
        self.assertLess(A.similarity('Sexy Woman Dominates Her Boyfriend', 'Sexy woman dominates his boyfriend'), A.THRESHOLD)
        self.assertGreaterEqual(A.similarity('Teen Fucks The Neighbor Tonight', 'Teen Fucks The Neighbors Tonight'), A.THRESHOLD)
        self.assertGreaterEqual(A.similarity('Blonde Babes Compilation 1', 'Blonde Babes Compilation'), A.THRESHOLD)

    def test_site_prefix_variant_needs_matching_site(self):
        name = "(XXX-) NewGirlPOV Blair Williams Blair's First Hardcore Video"
        sites = N.known_site_set(['New Girl POV'])
        good = self.hit("Blair's First Hardcore Video", site='New Girl POV', performers=['Blair Williams'])
        self.assertTrue(self.accept(name, good, 'site', sites=sites))
        bad = self.hit("Blair's First Hardcore Video", site='Other Studio', performers=['Blair Williams'])
        self.assertFalse(self.accept(name, bad, 'site', sites=sites))

    def test_nothing_left_after_removing_performers_is_no_match(self):
        name = '(XXX-) Mofos jenna foxx and zoey monroe fun'
        hit = self.hit('Jenna Foxx', site='Mofos', performers=['Jenna Foxx', 'Zoey Monroe'])
        self.assertFalse(self.accept(name, hit, sites=N.known_site_set(['Mofos'])) )

    def test_dated_variant_needs_exact_date_and_site(self):
        name = '(XXX-) NUBILEFILMS - 2012.09.14 - celeste.star.wake.with.me'
        self.assertTrue(self.accept(name, self.hit('Wake With Me', site='Nubile Films', date='2012-09-14'), 'dated'))
        self.assertFalse(self.accept(name, self.hit('Wake With Me', site='Nubile Films', date='2012-09-15'), 'dated'))
        self.assertFalse(self.accept(name, self.hit('Wake With Me', site='Other', date='2012-09-14'), 'dated'))


def miss_rec(clean=None, fallback=None, at=OLD):
    r = {'status': 'miss', 'checkedAt': at}
    if clean:
        r['clean'] = clean
    if fallback:
        r['fallback'] = fallback
    return r


class RetryTest(unittest.TestCase):
    NAME = '(XXX-) 4K_UHD_Living_Her_Best_Life'
    KEY = 'living her best life'

    def test_old_misses_with_new_variants_are_retried_first_and_only_with_new_requests(self):
        titles = {'premiumtv:movie:1': self.NAME,                       # old miss, cleaning differs
                  'premiumtv:movie:2': '(XXX-) Plain Title Here',      # old miss, nothing new to ask
                  'premiumtv:movie:3': '(XXX-) Fresh Unseen Name'}        # never asked
        base_key = A.adult_query(self.NAME)['key']
        cache = {base_key: miss_rec(), 'plain title here': miss_rec()}
        todo = A.pending_queries(titles, cache, NOW)
        self.assertEqual([t['key'] for t in todo], ['fresh unseen name', base_key])
        up = todo[1]
        self.assertTrue(up['skip_base'])
        self.assertEqual([v['q'] for v in up['variants']], ['Living Her Best Life'])
        self.assertNotIn('skip_base', todo[0])

    def test_marked_misses_wait_for_the_normal_30_day_retry(self):
        key = A.adult_query(self.NAME)['key']
        titles = {'premiumtv:movie:1': self.NAME}
        self.assertEqual(A.pending_queries(titles, {key: miss_rec(clean=N.CLEAN_VERSION, at='2026-11-20T00:00:00Z')}, NOW), [])
        todo = A.pending_queries(titles, {key: miss_rec(clean=N.CLEAN_VERSION, at='2026-10-01T00:00:00Z')}, NOW)
        self.assertEqual(len(todo), 1)
        self.assertNotIn('skip_base', todo[0])

    def test_lookup_skips_what_was_already_asked(self):
        aq = A.adult_query(self.NAME)
        v = N.variants(self.NAME)
        api = FakeApi({('/movies', 'Living Her Best Life'): {'data': [scene(7, 'Living Her Best Life', 'Studio')]}})
        c, _ = client(api)
        rec = A.lookup_title(c, aq, 'T', variants=v, skip_base=True)
        self.assertEqual((rec['status'], rec['via'], rec['tpdbId']), ('match', 'clean', 'uuid-7'))
        self.assertEqual(api.requests, [('/movies', 'Living Her Best Life')])   # no repeat of the first-pass terms

    def test_miss_is_still_a_miss_without_a_failed_request_and_none_after_one(self):
        aq = A.adult_query(self.NAME)
        c, _ = client(FakeApi({}))
        self.assertEqual(A.lookup_title(c, aq, 'T', variants=N.variants(self.NAME), skip_base=True)['status'], 'miss')
        c, _ = client(FakeApi({('/movies', 'Living Her Best Life'): 500}))
        self.assertIsNone(A.lookup_title(c, aq, 'T', variants=N.variants(self.NAME), skip_base=True))

    def test_run_step_retry_marks_records_keeps_fallback_and_never_repeats_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            write_titles(d, {'premiumtv:movie:1': self.NAME, 'premiumtv:movie:2': '(XXX-) Plain Title Here'})
            fb = {'stashdb': {'status': 'miss', 'checkedAt': OLD}}
            old_plain = miss_rec()
            (d / 'adult-tpdb.json').write_text(json.dumps({'version': 1, 'titles': {
                A.adult_query(self.NAME)['key']: miss_rec(fallback=fb), 'plain title here': old_plain}, 'performers': {}}))
            api = FakeApi({})
            c, _ = client(api)
            stats = A.run_step(d, client=c, now=NOW, stashdb_token='')
            self.assertEqual((stats['asked'], stats['upgraded']), (1, 1))
            self.assertEqual(api.requests, [('/movies', 'Living Her Best Life'), ('/scenes', 'Living Her Best Life')])
            cache = json.loads((d / 'adult-tpdb.json').read_text())['titles']
            rec = cache[A.adult_query(self.NAME)['key']]
            self.assertEqual((rec['status'], rec['clean']), ('miss', N.CLEAN_VERSION))
            self.assertEqual(rec['fallback'], fb)
            self.assertEqual(cache['plain title here'], old_plain)   # untouched: nothing new to ask
            # the next run does not ask it again
            api2 = FakeApi({}); c2, _ = client(api2)
            A.run_step(d, client=c2, now=NOW + timedelta(days=1), stashdb_token='')
            self.assertEqual(api2.requests, [])


class StashFallbackRetryTest(unittest.TestCase):
    NAME = '(XXX-) 4K_UHD_Living_Her_Best_Life'

    def test_old_stashdb_miss_is_retried_once_with_new_terms_only(self):
        key = A.adult_query(self.NAME)['key']
        cache = {key: miss_rec(fallback={'stashdb': {'status': 'miss', 'checkedAt': '2026-11-20T00:00:00Z'}},
                               at='2026-11-20T00:00:00Z')}
        todo = S.pending_stashdb({'premiumtv:movie:1': self.NAME}, cache, NOW)
        self.assertEqual(len(todo), 1)
        self.assertTrue(todo[0]['skip_base'])
        api = TS.FakeGraphql({'Living Her Best Life': TS.wrap([TS.scene(3, 'Living Her Best Life', 'Studio')])})
        c, _ = TS.stash_client(api)
        rec = S.lookup_title(c, todo[0], 'T', variants=todo[0]['variants'], skip_base=True)
        self.assertEqual((rec['status'], rec['source'], rec['via']), ('match', 'stashdb-scene', 'clean'))
        self.assertEqual(api.requests, ['Living Her Best Life'])
        # a miss is marked, so it is not retried until the normal 30 days are over
        cache2 = {key: S.record_stashdb_miss(cache[key], '2026-11-22T02:30:00Z')}
        self.assertEqual(S.pending_stashdb({'premiumtv:movie:1': self.NAME}, cache2, NOW), [])

    def test_fansdb_is_an_optional_third_source_with_its_own_fallback_key(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            name = '(XXX-) Some Creator - A Very Particular Clip Title'
            write_titles(d, {'premiumtv:movie:1': name})
            aq = A.adult_query(name)
            (d / 'adult-tpdb.json').write_text(json.dumps({'version': 1, 'titles': {
                aq['key']: miss_rec(clean=N.CLEAN_VERSION, fallback={'stashdb': {'status': 'miss', 'checkedAt': '2026-11-20T00:00:00Z', 'clean': 2}},
                                    at='2026-11-20T00:00:00Z')}, 'performers': {}}))
            api = TS.FakeGraphql({aq['q']: TS.wrap([TS.scene(4, 'A Very Particular Clip Title', 'Creator Hub', performers=['Some Creator'])])})
            fc, _ = TS.stash_client(api)
            stats = A.run_step(d, client=None, token='', now=NOW, stashdb_token='', fansdb_client=fc)
            self.assertEqual((stats['fansdbAsked'], stats['fansdbMatched']), (1, 1))
            rec = json.loads((d / 'adult-tpdb.json').read_text())['titles'][aq['key']]
            self.assertEqual((rec['status'], rec['source']), ('match', 'fansdb-scene'))
            # without the secret nothing runs and the run stays green
            d2 = Path(temp) / 'two'; d2.mkdir()
            write_titles(d2, {'premiumtv:movie:1': name})
            stats = A.run_step(d2, client=None, token='', now=NOW, stashdb_token='')
            self.assertEqual(stats['fansdbAsked'], 0)


if __name__ == '__main__':
    unittest.main()
