import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from tayvoriq_artifact_approval import FILES
from tayvoriq_restore_approved_bundle import restore_bundle


class RestoreApprovedBundleTest(unittest.TestCase):
    def setUp(self):
        self.metadata = dict(youtube=dict(title='Reviewed title'), tiktok=dict(caption='Reviewed caption'))
        self.job = dict(github_run_id='100', render_status='DONE', quality_report=dict(passed=True),
            text_package=dict(youtube_metadata=self.metadata['youtube'], tiktok_metadata=self.metadata['tiktok']),
            variants=dict(youtube_shorts=dict(text_package=dict(youtube_metadata=self.metadata['youtube'])),
                tiktok=dict(text_package=dict(tiktok_metadata=self.metadata['tiktok']))))
        self.files = {name:b'approved bytes' for name in FILES}
        self.files['job.json'] = (json.dumps(self.job, ensure_ascii=False, indent=2)+'\n').encode()
        self.files['tiktok_caption.txt'] = b'Reviewed caption\n'
        self.files['publication_quality_gate.json'] = json.dumps(dict(passed=True, quality_gates_weakened=False,
            targets=['youtube_shorts','tiktok'])).encode()
        self.decision = dict(schema='tayvoriq-artifact-approval', state='APPROVED', review_id='100',
            telegram_message_id=20, decision_id='user-clicked', decided_via='telegram_callback', studio_sha='a'*40,
            platform_metadata=self.metadata, files_sha256={k:hashlib.sha256(v).hexdigest() for k,v in self.files.items()})

    def download(self, url, timeout):
        self.assertTrue(url.startswith('https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/100/'))
        return io.BytesIO(self.files[url.rsplit('/',1)[1]])

    def test_exact_package_can_be_recovered_without_a_new_approval(self):
        with tempfile.TemporaryDirectory() as root:
            target=Path(root)/'bundle'
            restore_bundle(target,self.decision,'100',self.download)
            self.assertEqual({p.name:p.read_bytes() for p in target.iterdir()},self.files)

    def test_delivered_metadata_is_normalized_to_exactly_the_approved_bytes(self):
        original=json.loads(json.dumps(self.job))
        original['text_package']['youtube_metadata']['title']='Before binding'
        self.files['job.json']=(json.dumps(original,ensure_ascii=False,indent=2)+'\n').encode()
        self.files['tiktok_caption.txt']=b'Before binding'
        with tempfile.TemporaryDirectory() as root:
            target=restore_bundle(Path(root)/'bundle',self.decision,'100',self.download)
            for name,digest in self.decision['files_sha256'].items():
                self.assertEqual(hashlib.sha256((target/name).read_bytes()).hexdigest(),digest)

    def test_changed_media_or_quality_evidence_never_reaches_publisher(self):
        for name in ['short_youtube.mp4','short_tiktok.mp4','publication_quality_gate.json']:
            original=self.files[name]
            self.files[name]=b'changed bytes'
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                target=Path(root)/'bundle'
                with self.assertRaisesRegex(ValueError,'APPROVED_REVIEW_FILE_CHANGED'):
                    restore_bundle(target,self.decision,'100',self.download)
                self.assertFalse(target.exists())
            self.files[name]=original

    def test_pending_decision_cannot_trigger_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError,'TELEGRAM_BOUND_APPROVAL_REQUIRED'):
                restore_bundle(Path(root)/'bundle',{**self.decision,'state':'PENDING'},'100',self.download)

    def test_story_evidence_bound_by_the_approved_job_is_restored_and_checked(self):
        self.files['story-evidence.json']=b'Original story proof'
        self.job['story_evidence_sha256']=hashlib.sha256(self.files['story-evidence.json']).hexdigest()
        self.files['job.json']=(json.dumps(self.job,ensure_ascii=False,indent=2)+'\n').encode()
        self.decision['files_sha256']['job.json']=hashlib.sha256(self.files['job.json']).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            target=restore_bundle(Path(root)/'bundle',self.decision,'100',self.download)
            self.assertEqual((target/'story-evidence.json').read_bytes(),b'Original story proof')
        self.files['story-evidence.json']=b'Changed story proof'
        with tempfile.TemporaryDirectory() as root:
            target=Path(root)/'bundle'
            with self.assertRaisesRegex(ValueError,'STORY_EVIDENCE_CHANGED'):
                restore_bundle(target,self.decision,'100',self.download)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
