"""Read a fresh Git snapshot before handing a private worker its approved request."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time

from tayvoriq_contabo_handoff import identity


def snapshot(directory):
    subprocess.run(['git', '-C', str(directory), 'fetch', '--quiet', '--depth=1', 'origin', 'main'],
                   check=True, capture_output=True, timeout=30)
    return json.loads(subprocess.check_output(['git', '-C', str(directory), 'show',
                      'FETCH_HEAD:.github/state/tayvoriq-active-production-request.json'], text=True, timeout=15))


def matches(request, pointer, controller, worker):
    identity(request, pointer)
    return (pointer.get('state') == 'ACTIVE' and pointer.get('production_profile') == 'story_explainer_v1'
            and pointer.get('golden_path_run_id') == controller and pointer.get('execution_run_id') == worker)


def verify(directory, request, controller, worker, *, attempts=30):
    for attempt in range(attempts):
        pointer = snapshot(directory)
        if matches(request, pointer, controller, worker):
            print('STORY_WORKER_BINDING_CONFIRMED')
            return
        time.sleep(2)
    raise ValueError('STORY_WORKER_BINDING_NOT_CONFIRMED')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--control', type=Path, required=True)
    p.add_argument('--request', type=Path, required=True)
    p.add_argument('--controller', type=int, required=True)
    p.add_argument('--worker', type=int, required=True)
    a = p.parse_args()
    verify(a.control, json.loads(a.request.read_text()), a.controller, a.worker)
