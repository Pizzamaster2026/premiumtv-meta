"""Adult name cleaning round 2 (clean=3): webcam, catalogue codes, MAS/PF tags, scene cast. Offline."""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adult_names as N  # noqa: E402
import adult_tpdb as A  # noqa: E402
from test_adult_tpdb import scene  # noqa: E402


def r2(name):
    return [v for v in N.variants(name) if int(v.get('rev', 2)) >= 3]


class Round2VariantsTest(unittest.TestCase):
    def test_version_is_3(self):
        self.assertEqual(N.CLEAN_VERSION, 3)
        self.assertEqual(A.CLEAN_VERSION, 3)

    def test_webcam_month_and_iso(self):
        v = r2('(XXX-) CB_stella_and_stephan_September-10-2017_08-50-41')
        self.assertEqual([(x['label'], x['q'], x['exact_date']) for x in v], [('webcam', 'stella and stephan', '2017-09-10')])
        v = r2('(XXX-) CB Stella_And_Stephan №0079  2017-04-30 Live-Show')
        self.assertEqual([(x['label'], x['q'], x['exact_date']) for x in v], [('webcam', 'Stella And Stephan', '2017-04-30')])

    def test_catalogue_tag_release_name(self):
        v = r2('(XXX-) MAS Bangbus.17.12.20.Maddie.Winters')
        self.assertEqual(len(v), 1)
        self.assertEqual((v[0]['label'], v[0]['left'], v[0]['date']), ('tag-dated', 'Bangbus', '2017-12-20'))

    def test_code_and_fullvideo(self):
        self.assertEqual([x['q'] for x in r2('(XXX-) ANCI-004 Blonde Super Idol Special Scene 2. BO')], ['Blonde Super Idol Special'])
        self.assertEqual(r2('(XXX-) ANONV-1558'), [])
        self.assertEqual([x['q'] for x in r2('(XXX-) Full.Video.Blonde.Bombshell.Kendall.Kayden.Takes.A.Huge.Cock')],
                         ['Blonde Bombshell Kendall Kayden Takes A Huge Cock'])

    def test_scene_cast_needs_two_word_title(self):
        v = r2('(XXX-) Dark Side of Bree Scene 5. BO, Alex Gonz, Rocco Reed')
        self.assertEqual([(x['label'], x['q'], x['perfs']) for x in v], [('scene-cast', 'Dark Side of Bree', 'Alex Gonz & Rocco Reed')])
        self.assertEqual(r2('(XXX-) BUR-132 Scene 2. BO, J. Oshima'), [])


class Round2AcceptanceTest(unittest.TestCase):
    def hit(self, title, site='Some Site', performers=(), date='2017-09-10'):
        return scene(1, title, site, date=date, performers=[{'name': n, 'parent': {'name': n}} for n in performers])

    def test_webcam_needs_exact_date_and_credited_performers(self):
        spec = r2('(XXX-) CB_stella_and_stephan_September-10-2017_08-50-41')[0]
        wrong_date = self.hit('Stella and Stephan', performers=['Stella and Stephan'], date='2017-09-11')
        self.assertEqual(A.score_hit(spec, wrong_date, 'scene'), 0.0)
        good = self.hit('Stella and Stephan', performers=['Stella', 'Stephan'], date='2017-09-10')
        self.assertGreaterEqual(A.score_hit(spec, good, 'scene'), A.THRESHOLD)
        other = self.hit('Stella and Stephan', performers=['Someone Else'], date='2017-09-10')
        self.assertLess(A.score_hit(spec, other, 'scene'), A.THRESHOLD)

    def test_scene_cast_requires_credited_performer(self):
        spec = r2('(XXX-) Dark Side of Bree Scene 5. BO, Alex Gonz, Rocco Reed')[0]
        self.assertGreaterEqual(A.score_hit(spec, self.hit('Dark Side of Bree', performers=['Alex Gonz', 'Rocco Reed']), 'scene'), A.THRESHOLD)
        self.assertLess(A.score_hit(spec, self.hit('Dark Side of Bree', performers=['Nobody Known']), 'scene'), A.THRESHOLD)


if __name__ == '__main__':
    unittest.main()
