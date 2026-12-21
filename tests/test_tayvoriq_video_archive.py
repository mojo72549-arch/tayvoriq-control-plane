import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from tayvoriq_video_archive import ARCHIVE, build, platform_receipts


class ArchiveTest(unittest.TestCase):
    def test_rejected_version_is_archived_without_becoming_a_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            request=dict(request_id='story-example',golden_path_run_id=123,source_context_sha256='a'*64,
                production_completion=dict(state='REVIEW_READY',golden_path_run_id=123,telegram_message_id=10,quality_gates_weakened=False))
            decision=dict(schema='tayvoriq-artifact-approval',state='REJECTED',review_id='123',request_id='story-example',
                source_context_sha256='a'*64,telegram_message_id=10,rework=dict(previous_version=dict(
                    state='ARCHIVED_REJECTED',archived_at='2026-11-30T18:00:00Z')))
            for path,value in [('requests/example.json',request),('.automation/tayvoriq-artifact-decisions/123.json',decision)]:
                target=root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(json.dumps(value))
            first=build(root);record=first['records'][0]
            self.assertEqual(record['kind'],'rejected_version');self.assertFalse(record['fully_published'])
            self.assertFalse(record['publication_offered']);self.assertIsNone(record['published_at'])
            self.assertTrue(record['videos']['youtube'].endswith('/123/short_youtube.mp4'))
            target=root/ARCHIVE;target.parent.mkdir(parents=True);target.write_text(json.dumps(first))
            self.assertEqual(build(root),first)
            target.unlink();decision['source_context_sha256']='b'*64
            (root/'.automation/tayvoriq-artifact-decisions/123.json').write_text(json.dumps(decision))
            self.assertEqual(build(root)['records'],[])

    def receipt(self):
        return {'review_id': '123', 'platform': 'youtube', 'privacy': 'public',
                'video_id': '12345678901', 'url': 'https://www.youtube.com/shorts/12345678901',
                'published_at': '2026-11-25T10:26:23Z', 'idempotency_lock': True}

    def test_claim_or_approval_does_not_count_as_publication(self):
        for state in ('UPLOAD_STARTED', 'APPROVED', 'PENDING'):
            self.assertIsNone(platform_receipts({'review_id': '123', 'state': state}, {}, '123'))
        for key, value in [('privacy', 'private'), ('review_id', '124'),
                           ('idempotency_lock', False), ('url', 'https://evil.example/video'),
                           ('published_at', None)]:
            self.assertIsNone(platform_receipts({**self.receipt(), key: value}, {}, '123'))

    def test_youtube_success_and_tiktok_package_remain_partial(self):
        receipt = {**self.receipt(), 'tiktok_status': 'MANUAL_UPLOAD_REQUIRED'}
        result = platform_receipts(receipt, {}, '123')
        self.assertEqual(result['youtube']['status'], 'PUBLISHED')
        self.assertEqual(result['tiktok']['status'], 'MANUAL_UPLOAD_REQUIRED')
        receipt['tiktok'] = {'status': 'PUBLISHED', 'verified': True,
                             'url': 'https://www.tiktok.com/@tayvoriqofficial/video/123',
                             'published_at': '2026-11-25T11:00:00Z'}
        self.assertEqual(platform_receipts(receipt, {}, '123')['tiktok']['status'], 'PUBLISHED')
        receipt['tiktok']['verified'] = False
        self.assertEqual(platform_receipts(receipt, {}, '123')['tiktok']['status'], 'MANUAL_UPLOAD_REQUIRED')

    def test_tiktok_ids_are_tracked_without_copying_youtube_time(self):
        row = dict(self.receipt(), tiktok_status='TIKTOK_PUBLISHED', decision_id='decision',
                   tiktok_post_ids=['7721292633318149379'])
        self.assertEqual(platform_receipts(row,{},'123')['tiktok']['status'],'UNVERIFIED')
        tt = platform_receipts(row,{'decision_id':'decision'},'123')['tiktok']
        self.assertEqual(tt['status'],'POST_IDS_RECEIVED')
        self.assertIsNone(tt['published_at'])

    def test_archive_survives_queue_changes_and_repeated_builds(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / '.automation/tayvoriq-publications/123.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.receipt()))
            first = build(root)
            self.assertFalse(first['records'][0]['fully_published'])
            self.assertTrue(first['records'][0]['workflow_complete'])
            self.assertEqual(first['records'][0]['state'], 'PUBLISHED')
            self.assertEqual(first['records'][0]['required_platforms'], ['youtube'])
            self.assertEqual(first['records'][0]['optional_platforms'], ['tiktok'])
            self.assertEqual(first['records'][0]['platforms']['tiktok']['status'], 'UNVERIFIED')
            self.assertFalse(first['records'][0]['publication_offered'])
            self.assertIsNone(first['records'][0]['quality'])
            target = root / ARCHIVE
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(first))
            self.assertEqual(build(root), first)

    def test_retiring_a_request_keeps_original_archive_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            publication=root/'.automation/tayvoriq-publications/123.json'
            publication.parent.mkdir(parents=True)
            publication.write_text(json.dumps(self.receipt()))
            request=root/'requests/request-123.json'
            request.parent.mkdir()
            request.write_text(json.dumps({'request_id':'request-123','golden_path_run_id':123,
                'topic':'Geprüftes Originalthema','source_context':{'sources':[{'url':'https://source.example/'}]},
                'state_history':[{'state':'APPROVED','at':'2026-11-25T10:00:00Z'}]}))
            first=build(root)
            archive=root/ARCHIVE;archive.parent.mkdir(parents=True)
            archive.write_text(json.dumps(first))
            request.unlink()
            self.assertEqual(build(root),first)
            publication.unlink()
            self.assertEqual(build(root),first)

    def test_existing_youtube_archive_is_released_without_claiming_tiktok_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            record = dict(review_id='123', run_id=123, request_id='request-123',
                state='PARTIALLY_PUBLISHED', fully_published=False,
                platforms={'youtube': dict(status='PUBLISHED', video_id='12345678901',
                    url='https://www.youtube.com/watch?v=12345678901'),
                    'tiktok': dict(status='MANUAL_UPLOAD_REQUIRED', url=None)})
            target=root/ARCHIVE;target.parent.mkdir(parents=True)
            target.write_text(json.dumps({'schema':'tayvoriq-video-archive-v1','records':[record]}))
            first=build(root);archived=first['records'][0]
            self.assertTrue(archived['workflow_complete'])
            self.assertFalse(archived['fully_published'])
            self.assertEqual(archived['platforms']['tiktok'],record['platforms']['tiktok'])
            self.assertEqual(archived['state'],'PUBLISHED')
            target.write_text(json.dumps(first))
            self.assertEqual(build(root),first)
            archived['platforms']['youtube']['url']='https://evil.example/12345678901'
            target.write_text(json.dumps(first))
            self.assertFalse(build(root)['records'][0]['workflow_complete'])

    def test_historical_platform_receipt_is_retained_without_a_separate_ledger(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            path=root/'.automation/tayvoriq-reviews/123.json'
            path.parent.mkdir(parents=True)
            review={'review_id':'123','status':'APPROVED','platform_upload_performed':True,
                'publication_pending':False,'upload_status':'PUBLISHED_YOUTUBE','youtube_privacy':'public',
                'published_at':'2026-08-16T07:16:00Z','approved_at':'2026-08-16T07:15:00Z',
                'tiktok_status':'MANUAL_UPLOAD_REQUIRED','published_payload':{'title':'Historisches Original'},
                'youtube':{'video_id':'12345678901','url':'https://www.youtube.com/shorts/12345678901'}}
            path.write_text(json.dumps(review))
            records=build(root)['records']
            self.assertEqual(len(records),1)
            self.assertEqual(records[0]['topic'],'Historisches Original')
            self.assertFalse(records[0]['fully_published'])
            self.assertEqual(records[0]['platforms']['youtube']['receipt_kind'],'legacy_review_publication_result')
            review['platform_upload_performed']=False
            path.write_text(json.dumps(review))
            self.assertEqual(build(root)['records'],[])
