"""Recover a missing Actions artifact from the exact hash-bound review files."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen

from tayvoriq_artifact_approval import validate_decision, verify_package

REVIEW_BASE = 'https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/'


def restore_bundle(destination, decision, review_id, download=urlopen):
    validate_decision(decision, review_id)
    destination = Path(destination)
    if destination.exists():
        raise ValueError('RESTORE_DESTINATION_ALREADY_EXISTS')
    with tempfile.TemporaryDirectory() as temporary:
        temporary = Path(temporary)

        def receive(item):
            name, expected = item
            with download(REVIEW_BASE + review_id + '/' + name, timeout=60) as response:
                data = response.read(100 * 1024 * 1024 + 1)
            if len(data) > 100 * 1024 * 1024:
                raise ValueError('RESTORE_FILE_TOO_LARGE:' + name)
            (temporary / name).write_bytes(data)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(receive, decision['files_sha256'].items()))
        # Pages retains the delivered job before the review binding adds platform
        # copy. Recreate only that deterministic binding, then require every
        # byte to match the already approved hashes, including both MP4 files.
        job_path = temporary / 'job.json'
        if hashlib.sha256(job_path.read_bytes()).hexdigest() != decision['files_sha256']['job.json']:
            job = json.loads(job_path.read_text())
            if str(job['github_run_id']) != review_id:
                job['checkpoint_origin_run_id'] = job['github_run_id']
                job['github_run_id'] = review_id
            metadata = decision.get('platform_metadata')
            if metadata:
                job['text_package'].update(youtube_metadata=metadata['youtube'], tiktok_metadata=metadata['tiktok'])
                job['variants']['youtube_shorts']['text_package']['youtube_metadata'] = metadata['youtube']
                job['variants']['tiktok']['text_package']['tiktok_metadata'] = metadata['tiktok']
            job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + '\n')
        caption = temporary / 'tiktok_caption.txt'
        if (hashlib.sha256(caption.read_bytes()).hexdigest() != decision['files_sha256']['tiktok_caption.txt']
                and decision.get('platform_metadata')):
            caption.write_text(decision['platform_metadata']['tiktok']['caption'] + '\n')
        verify_package(temporary, decision, review_id)
        job = json.loads(job_path.read_text())
        if job.get('story_evidence_sha256'):
            expected = job['story_evidence_sha256']
            if not re.fullmatch(r'[a-f0-9]{64}', expected):
                raise ValueError('STORY_EVIDENCE_HASH_INVALID')
            receive(('story-evidence.json', expected))
            if hashlib.sha256((temporary / 'story-evidence.json').read_bytes()).hexdigest() != expected:
                raise ValueError('STORY_EVIDENCE_CHANGED')
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(temporary, destination)
    return destination


if __name__ == '__main__':
    import sys
    review_id = sys.argv[1]
    decision = json.loads((Path('.automation/tayvoriq-artifact-decisions') / (review_id + '.json')).read_text())
    root = Path('approved-artifact/implementation/site/tayvoriq/runs') / review_id
    print('Restored verified approved bundle:', restore_bundle(root, decision, review_id))
