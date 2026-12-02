import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_series_progress import next_episode, require_next_story

class SeriesProgressTests(unittest.TestCase):
    def setUp(self):
        self.season={'series_id':'history','season_id':'s1','episodes':[{'episode_id':f'e{i}','episode_number':i} for i in (1,2,3)]}
    def record(self,i):
        return {'request_id':f'story-{i}','source_context':{'story_plan':{'series_id':'history','season_id':'s1',**self.season['episodes'][i-1]}},
                'platforms':{'youtube':{'status':'PUBLISHED','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK'},'tiktok':{'status':'MANUAL_UPLOAD_REQUIRED'}}}
    def archive(self,*records):
        return {'schema':'tayvoriq-video-archive-v1','records':list(records)}
    def test_next_moves_after_verified_youtube_independent_of_tiktok(self):
        self.assertEqual(next_episode(self.season,self.archive(self.record(1),self.record(2)))['episode_number'],3)
    def test_wrong_season_and_rejected_version_do_not_advance(self):
        first=self.record(1); first['source_context']['story_plan']['season_id']='other'
        self.assertEqual(next_episode(self.season,self.archive(first,{**self.record(1),'kind':'rejected_version'}))['episode_number'],1)
    def test_missing_archive_is_not_an_empty_archive(self):
        with self.assertRaisesRegex(ValueError,'STORY_ARCHIVE_UNAVAILABLE'):
            next_episode(self.season,{})
