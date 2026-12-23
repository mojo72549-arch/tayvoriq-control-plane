"""No channel access, renders of real stories, or external services."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from tayvoriq_space_series import angle, series_brief, series_adjustment, ANGLES, LIFE, VIEW, WORLDS
from tayvoriq_subscribe_cue import matches, cue, verified_variant
from tayvoriq_platform_trends import rank


def sample(h=72):
    return [dict(platform='youtube',source='youtube_studio',video_id=str(n),checkpoint=h,
                 category='weltall',scope='science_future',format='short',space_series=LIFE if n<3 else WORLDS,
                 published_at='2026-12-20T08:00:00+01:00',
                 metrics=dict(views=300,followers_gained=3 if n<3 else 0)) for n in range(6)]


class SubscriberTests(unittest.TestCase):
    def test_questions_and_closing_lines(self):
        for question, series in [('Wie groß sähe Jupiter von Europa aus?',VIEW),('Ozean auf Europa?',LIFE),
                                 ('Venus und Merkur',WORLDS),('Mondfinsternis',VIEW),('Wasser auf Enceladus',LIFE)]:
            self.assertEqual(angle(question)[0],series)
        for _,_,lines in ANGLES:
            for line in lines:
                self.assertTrue(line.startswith('Abonniere TAYVORIQ') and 8<=len(line.split())<=14)

    def test_assignment_separate_from_facts_and_schedule(self):
        c=dict(category='weltall',trend_scope='science_future',title='Wolken auf der Venus',
               cta_text='Original',source_context={'story_first_script_body':'Antwort','retention_v5':{'hook':'Was?'}})
        original=deepcopy(c)
        results=[series_brief(c,'2026-12-'+d,slot,[]) for d in ('24','25') for slot in ('morning','midday')]
        self.assertEqual(c,original)
        a,b,d,e=[p['planned_variant'] for _,p in results]
        self.assertTrue(a==e and b==d and a!=b)
        for obj,_ in results:
            ctx=obj['source_context']
            self.assertEqual(ctx['story_first_script_body'],'Antwort')
            self.assertEqual(ctx['retention_v5'],dict(hook='Was?',cta_text=obj['cta_text']))
        for extra in [dict(sensitive_story=True),dict(category='finance'),dict(open_loop_status='HARD')]:
            self.assertFalse(series_brief(dict(c,**extra),'2026-12-24','morning',[])[1])
        self.assertEqual(series_brief(c,'2026-12-23','morning',[]),(c,{}))

    def test_only_unique_mature_eligible_samples(self):
        f=lambda rows:series_adjustment('Enceladus',rows)
        self.assertTrue(0<f(sample())<4)
        self.assertEqual(f(sample(24)),0)
        self.assertEqual(f(sample()[:-1]*3),0)
        self.assertEqual(f(sample()+sample(168)),f(sample(168)))
        for patch in [dict(source='youtube_public'),dict(format='long'),dict(platform='tiktok'),
                      dict(metrics=dict(views=999,followers_gained=None))]:
            rows=sample()
            rows[0].update(patch)
            self.assertEqual(f(rows),0)

    def test_feedback_has_no_tiktok_effect(self):
        candidates=[dict(category='weltall',trend_scope='science_future',title=x) for x in ('Enceladus','Venus')]
        scores=rank(candidates,'morning',[],sample(),datetime.now(timezone.utc))
        self.assertEqual(scores['youtube'][0]['title'],'Enceladus')
        self.assertTrue(all(x['score']==0 for x in scores['tiktok']))

    def test_youtube_mux_only_and_end_timing(self):
        root=Path('/tmp/fixture')
        for path,match in [('media/job/youtube_shorts',True),('media/job/tiktok',False),('other/youtube_shorts',False)]:
            folder=root/path
            args=['-y','-i',str(folder/'short_silent.mp4'),'-i','voice','-filter_complex','audio',
                  '-map','0:v:0','-c:v','copy','-t','31',str(folder/'short.mp4')]
            self.assertIs(matches(args,root),match)
        self.assertIn('0:00:26.90,0:00:28.75',cue(28.75))
        self.assertIn('Abonnieren',cue(28.75))

    def test_unverified_or_changed_export_never_counts_as_b(self):
        with tempfile.TemporaryDirectory() as tmp:
            job=Path(tmp)
            (job/'youtube_shorts').mkdir()
            brief=dict(retention=dict(cta_text='Ende'),source_context=dict(platform_production=dict(planned_variant='B')))
            text=dict(script='Antwort. Ende')
            self.assertIsNone(verified_variant(job,brief,text))
            video=job/'short_youtube.mp4'
            video.write_bytes(b'fixture')
            (job/'youtube_shorts/short.cue-sha256').write_text(sha256(video.read_bytes()).hexdigest())
            self.assertEqual(verified_variant(job,brief,text),'B')
            video.write_bytes(b'changed')
            self.assertIsNone(verified_variant(job,brief,text))
            brief['source_context']['platform_production']['planned_variant']='A'
            self.assertEqual(verified_variant(job,brief,text),'A')
            self.assertIsNone(verified_variant(job,brief,dict(script='Other')))


if __name__ == '__main__':
    unittest.main()
