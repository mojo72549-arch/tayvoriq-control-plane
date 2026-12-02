import copy
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_story_profile as story
import tayvoriq_orchestration_contract as contract
import tayvoriq_story_dispatch as dispatch


class StoryProfileTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads((Path(__file__).resolve().parents[1] /
                               "config/story-episodes/eisenbahn-uhrzeit.json").read_text())

    def request(self):
        return story.make_request(self.plan, action_id="test-story-approval", actor="control_center",
                                  approved_at="2026-11-30T12:00:00Z")

    def test_all_supported_story_durations_are_part_of_the_bound_contract(self):
        for seconds in (90, 150):
            with self.subTest(seconds=seconds):
                request = self.request()
                request["target_duration"] = seconds
                with self.assertRaises(SystemExit):
                    contract.validate(request)
        contract.validate(self.request(), require_claimable=True)

    def test_wrong_sources_profile_or_script_cannot_reuse_the_approval(self):
        original = self.request()
        for mutate in (lambda r: r.update(production_profile="unknown"),
                       lambda r: r["source_context"]["story_plan"]["scenes"][6].update(spoken="Im Jahr 2020."),
                       lambda r: r["source_context"]["sources"].pop(),
                       lambda r: r.update(story_plan_sha256="0" * 64)):
            request = copy.deepcopy(original)
            mutate(request)
            with self.assertRaises(SystemExit):
                contract.validate(request)

    def test_story_narrative_and_source_origin_are_required(self):
        plan = copy.deepcopy(self.plan)
        plan["scenes"][0]["beat"] = "setup"
        with self.assertRaisesRegex(ValueError, "NARRATIVE"):
            story.validate_plan(plan)
        plan = copy.deepcopy(self.plan)
        for source in plan["sources"]:
            source["reporting_origin"] = "same press release"
        with self.assertRaisesRegex(ValueError, "INDEPENDENT"):
            story.validate_plan(plan)

    def test_telegram_requires_a_real_callback_message(self):
        with self.assertRaisesRegex(ValueError, "TELEGRAM"):
            story.make_request(self.plan, action_id="telegram-test-approval", actor="telegram_callback",
                               approved_at="2026-11-30T12:00:00Z")

    def test_uncertain_dispatch_is_observed_without_sending_again(self):
        request = {"request_id": "story-test-approval", "story_pending_at": "2026-11-30T12:00:00Z",
                   "story_dispatch_submitted_at": "2026-11-30T12:00:00Z"}
        with patch.object(dispatch, "api", return_value={"workflow_runs": []}), patch.object(dispatch.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "ACK_REQUIRED"):
                dispatch.bind_dispatch(request, Path("request.json"), {}, "2026-11-30T12:01:00Z")
            run.assert_not_called()

    def test_story_approval_is_read_from_the_push_in_a_shallow_checkout(self):
        legacy = Path(".github/run-now/tayvoriq-story-start.json")
        intent = Path("state/story-intents/garbo-approval.json")
        garbo = {"episode_id": "garbo", "action_id": "garbo-approval", "requested_via": "control_center"}

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "origin"
            clone = Path(directory) / "checkout"

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

            repo.mkdir()
            git("init", "-q")
            git("config", "user.name", "Story tests")
            git("config", "user.email", "story-tests@example.invalid")
            dispatch.write(repo / legacy, {"episode_id": "eisenbahn-uhrzeit"})
            git("add", ".")
            git("commit", "-qm", "Save the previous manual approval")
            before = git("rev-parse", "HEAD")
            dispatch.write(repo / intent, garbo)
            git("add", str(intent))
            git("commit", "-qm", "Approve GARBO")
            after = git("rev-parse", "HEAD")
            (repo / "status.json").write_text("{}\n")
            git("add", "status.json")
            git("commit", "-qm", "Record unrelated status")
            unrelated = git("rev-parse", "HEAD")
            subprocess.run(["git", "clone", "-q", "--depth=1", repo.as_uri(), str(clone)], check=True)

            for start, end, expected in ((before, after, garbo), (after, unrelated, None)):
                with self.subTest(start=start, end=end):
                    result = subprocess.check_output([
                        sys.executable, "-c", "import json,sys; from tayvoriq_story_dispatch import push_payload; "
                        "print(json.dumps(push_payload(sys.argv[1], sys.argv[2])))",
                        start, end,
                    ], cwd=clone, env={**os.environ, "PYTHONPATH": str(Path(dispatch.__file__).parent)}, text=True)
                    self.assertEqual(json.loads(result), expected)

    def test_receipt_route_requires_terminal_worker_with_the_exact_source_binding(self):
        pointer = dict(request_id='old-request', golden_path_run_id=10, execution_run_id=11,
                       source_context_sha256='a'*64)
        receipt = dict(schema='tayvoriq-contabo-worker-v1', status='FAILED', request_id='old-request',
                       controller_run_id=10, worker_run_id=11, source_context_sha256='a'*64)
        for field, value in [(None, None), ('status', 'RUNNING'), ('worker_run_id', 12),
                             ('source_context_sha256', 'b'*64)]:
            row = dict(receipt)
            if field: row[field] = value
            responses = [subprocess.CalledProcessError(1, ['gh','api']),
                         {'content':base64.b64encode(json.dumps(row).encode()).decode()}]
            with self.subTest(field=field), patch.object(dispatch, 'api', side_effect=responses):
                self.assertEqual(dispatch.worker_finished(pointer), field is None)

    def test_additional_continuation_requires_progress_from_the_exact_worker(self):
        request = self.request()
        pointer = dict(golden_path_run_id=10, execution_run_id=11)
        progress = dict(schema='tayvoriq-production-progress-v1', production_profile=story.PROFILE,
                        request_id=request['request_id'], source_context_sha256=request['source_context_sha256'],
                        run_id=10, worker_run_id=11, current={'phase':'voice','scene':3}, completed_phases=['script','scenes'])
        self.assertEqual(dispatch.checkpoint_score(request,pointer,progress),2)
        self.assertEqual(dispatch.checkpoint_score(request,pointer,{**progress,'worker_run_id':12}),0)
        self.assertEqual(dispatch.checkpoint_score(request,pointer,{**progress,'source_context_sha256':'0'*64}),0)
        self.assertEqual(dispatch.checkpoint_score(request,pointer,{**progress,'current':{'phase':'voice','scene':1}}),0)
        progress.update(current={'phase':'quality'},completed_phases=['voice','render'])
        self.assertEqual(dispatch.checkpoint_score(request,pointer,progress),2*len(self.plan['scenes']))

    def test_catalogue_episodes_keep_their_own_present_day_context(self):
        plans=story.catalog(Path(__file__).resolve().parents[1]/'config/story-episodes')
        self.assertGreaterEqual(len(plans),2)
        for plan in plans:
            request=story.make_request(plan,action_id='catalogue-'+plan['episode_id'],actor='control_center',
                                       approved_at='2026-11-30T13:00:00Z')
            contract.validate(request,require_claimable=True)
            expected=' '.join(scene['spoken'] for scene in plan['scenes'] if scene['beat']=='present')
            self.assertEqual(request['source_context']['fallback_editorial_answers']['personal_impact'],expected)
        broken=copy.deepcopy(self.plan)
        broken['scenes'][6].pop('graphic')
        with self.assertRaisesRegex(ValueError,'GRAPHIC'):
            story.validate_plan(broken)


if __name__ == "__main__":
    unittest.main()
