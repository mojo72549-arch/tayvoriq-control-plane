"""Portable actual failed-attempt evidence; no providers or scratch dependency."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_editorial_cpu_continuation as cpu


class CpuContinuationTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((ROOT / "tests/fixtures/tayvoriq_editorial_cpu_continuation_46167059868.json").read_text())
        self.request, self.proof = fixture["request"], fixture["proof"]
        self.controller, self.worker, self.attempt = 46167029464, 46167059868, 1
        self.original = copy.deepcopy(self.request["editorial_recovery"])
        # Deliberately synthetic tested candidate. No fixture claims that this
        # SHA is a deployed or actually verified production implementation.
        self.green = {"schema": "tayvoriq-production-green-v1", "implementation_repository": cpu.STUDIO,
                      "implementation_sha": "a" * 40, "verification_run_id": "123456",
                      "full_preflight_passed": True, "editorial_checkpoint_repair_verified": True,
                      "editorial_cpu_budget_verified": True, "quality_gates_weakened": False,
                      "editorial_cpu_budget_contract": dict(cpu.RUNTIME_BUDGET_CONTRACT),
                      "editorial_contract_hashes": cpu.shared_contract_hashes()}

    def validate(self, **kwargs):
        args = dict(controller=self.controller, worker=self.worker, worker_attempt=self.attempt)
        args.update(kwargs)
        return cpu.validate_cpu_stop_proof(self.request, self.proof, **args)

    def build(self):
        return cpu.build_cpu_continuation(self.request, self.proof, self.green, controller=self.controller,
                                         worker=self.worker, worker_attempt=self.attempt)

    def bound(self):
        return {**self.build(), "controller_run_id": 46170000001, "worker_run_id": 46170000002,
                "state": "DISPATCHED"}

    def runtime(self, plan):
        return cpu.verify_runtime_continuation(self.original, plan, controller=46170000001,
                                               implementation=self.green["implementation_sha"])

    def rehash_document(self, path):
        record = self.proof["files"][path]
        record["content_sha256"] = cpu.digest(record["document"])

    def rewrite_console(self, events):
        text = "\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n"
        self.proof["console_evidence"] = {"text": text, "file_sha256": hashlib.sha256(text.encode()).hexdigest()}

    def console_events(self):
        return [json.loads(line) for line in self.proof["console_evidence"]["text"].splitlines()]

    def test_actual_archived_failure_and_older_checkpoint_are_bound(self):
        checked = self.validate()
        self.assertEqual(checked["original_plan_content_sha256"],
                         "dfbf43e6d23861d4e2c164245a736465b13334cbb4a6d8b7bbe4dc040df942b4")
        self.assertEqual(checked["checkpoint_content_sha256"],
                         "962e856f82a3ee4ed742400c0adad0393e848b372e48431e40ac7a1233f09e16")
        self.assertEqual(checked["file_content_sha256"][cpu.FILES[0]],
                         "bbe8bbb3326d8638814c1b36725d25245239bd848cbd72a5d61339873e622c58")
        self.assertEqual(self.proof["files"][cpu.FILES[1]]["document"]["run_id"], "46162895881")
        self.assertEqual(checked["failed_worker_run_id"], self.worker)

    def test_original_request_and_plan_are_never_mutated(self):
        before = copy.deepcopy((self.request, self.proof, self.green))
        plan = self.build()
        self.assertEqual((self.request, self.proof, self.green), before)
        self.assertEqual(plan["repair_kind"], cpu.KIND)
        self.assertEqual(plan["planned_technical_continuations"], 1)
        self.assertFalse(plan["voice_reuse_allowed"])
        self.assertFalse(plan["quality_gates_weakened"])
        self.assertEqual(plan["runtime_budget_contract"], cpu.BUDGET)
        self.assertEqual(plan["compiled_plan_sha256"], self.original["compiled_plan_sha256"])

    def test_missing_proof_and_unready_green_do_not_authorize_work(self):
        self.assertIsNone(cpu.build_cpu_continuation(self.request, None, self.green,
            controller=self.controller, worker=self.worker, worker_attempt=1))
        for key in ("full_preflight_passed", "editorial_checkpoint_repair_verified", "editorial_cpu_budget_verified"):
            with self.subTest(key=key):
                good = self.green[key]
                self.green[key] = False
                self.assertIsNone(self.build())
                self.green[key] = good
        self.green["implementation_sha"] = self.proof["implementation_sha"]
        self.assertIsNone(self.build())

    def test_all_four_shared_modules_must_match_the_verified_candidate(self):
        self.assertEqual(len(self.green["editorial_contract_hashes"]), 4)
        for name in cpu.SHARED_FILES:
            with self.subTest(name=name):
                saved = self.green["editorial_contract_hashes"][name]
                self.green["editorial_contract_hashes"][name] = "0" * 64
                self.assertIsNone(self.build())
                self.green["editorial_contract_hashes"][name] = saved

    def test_green_must_prove_the_exact_runtime_budget_contract(self):
        for key in cpu.RUNTIME_BUDGET_CONTRACT:
            with self.subTest(key=key):
                old = self.green["editorial_cpu_budget_contract"][key]
                self.green["editorial_cpu_budget_contract"][key] = old + 1
                self.assertIsNone(self.build())
                self.green["editorial_cpu_budget_contract"][key] = old

    def test_existing_durable_claim_is_consumed_even_for_a_different_fix(self):
        self.request["editorial_cpu_recovery"] = self.build()
        self.green["implementation_sha"] = "b" * 40
        with self.assertRaisesRegex(cpu.CpuContinuationError, "ALREADY_USED"):
            self.build()
        self.request["editorial_cpu_recovery"] = None
        with self.assertRaisesRegex(cpu.CpuContinuationError, "ALREADY_USED"):
            self.build()

    def test_durable_history_also_prevents_another_technical_claim(self):
        self.request["editorial_cpu_recovery_history"] = [{"repair_kind": cpu.KIND, "state": "FAILED"}]
        with self.assertRaisesRegex(cpu.CpuContinuationError, "ALREADY_USED"):
            self.build()

    def test_stale_worker_attempt_or_other_execution_is_rejected(self):
        for change in ({"worker_attempt": 2}, {"worker": 46167059869}, {"controller": 46167029465}):
            with self.subTest(change=change), self.assertRaises(cpu.CpuContinuationError):
                self.validate(**change)
        self.proof["worker_run_attempt"] = 2
        with self.assertRaisesRegex(cpu.CpuContinuationError, "WORKER_API_PROOF"):
            self.validate()

    def test_nonterminal_or_other_workflow_api_snapshot_is_rejected(self):
        for key, value in (("worker_status", "in_progress"), ("worker_conclusion", "success"),
                           ("worker_workflow", "unrelated.yml"), ("worker_head_branch", "feature/test")):
            with self.subTest(key=key):
                saved = self.proof[key]
                self.proof[key] = value
                with self.assertRaisesRegex(cpu.CpuContinuationError, "WORKER_API_PROOF"):
                    self.validate()
                self.proof[key] = saved

    def test_document_tampering_is_rejected_before_identity_evaluation(self):
        self.proof["files"][cpu.FILES[0]]["document"]["implementation_sha"] = "b" * 40
        with self.assertRaisesRegex(cpu.CpuContinuationError, "DOCUMENT_HASH_MISMATCH"):
            self.validate()

    def test_rehashed_unrelated_manifest_still_fails_binding(self):
        self.proof["files"][cpu.FILES[0]]["document"]["execution_run_id"] = "46167059869"
        self.rehash_document(cpu.FILES[0])
        with self.assertRaisesRegex(cpu.CpuContinuationError, "MANIFEST_BINDING_MISMATCH"):
            self.validate()

    def test_preserved_checkpoint_cannot_be_relabeled_as_the_failed_run(self):
        self.proof["files"][cpu.FILES[1]]["document"]["run_id"] = str(self.controller)
        self.rehash_document(cpu.FILES[1])
        with self.assertRaisesRegex(cpu.CpuContinuationError, "CHECKPOINT_LINEAGE_MISMATCH"):
            self.validate()

    def test_changed_canonical_editorial_decision_or_source_is_rejected(self):
        self.request["editorial_recovery"]["compiled_plan_sha256"] = "b" * 64
        with self.assertRaisesRegex(cpu.CpuContinuationError, "CANONICAL_ORIGINAL_PLAN_CHANGED"):
            self.validate()
        self.request["editorial_recovery"] = copy.deepcopy(self.original)
        self.request["source_context"]["new_unapproved_fact"] = "unapproved"
        with self.assertRaisesRegex(cpu.CpuContinuationError, "APPROVED_REQUEST_MISMATCH"):
            self.validate()

    def test_voice_quality_failure_without_exact_cpu_timeout_is_ineligible(self):
        events = self.console_events()
        events[0]["pre_render_voice_attempt"]["reason"] = "voice_transcript_similarity_too_low"
        self.rewrite_console(events)
        with self.assertRaisesRegex(cpu.CpuContinuationError, "TIMEOUT_EVENT_INVALID"):
            self.validate()

    def test_missing_repeated_or_fabricated_timeout_summaries_are_rejected(self):
        original_events = self.console_events()
        for events in (original_events[1:], [original_events[0], *original_events],
                       [{**original_events[0]}, *original_events[1:]]):
            changed = copy.deepcopy(events)
            if len(changed) == 4:
                changed[1]["pre_render_voice_attempt"]["attempt"] = 1
            with self.subTest(count=len(changed)):
                self.rewrite_console(changed)
                with self.assertRaisesRegex(cpu.CpuContinuationError, "THREE_TIMEOUTS_UNPROVEN"):
                    self.validate()
        self.rewrite_console(original_events)
        self.proof["timed_out_takes"][0]["timeout_seconds"] = 360
        with self.assertRaisesRegex(cpu.CpuContinuationError, "DECLARED_TIMEOUTS_MISMATCH"):
            self.validate()

    def test_console_bytes_and_terminal_report_must_match(self):
        original = copy.deepcopy(self.proof["console_evidence"])
        self.proof["console_evidence"]["text"] += "unverified extra bytes"
        with self.assertRaisesRegex(cpu.CpuContinuationError, "CONSOLE_HASH_MISMATCH"):
            self.validate()
        self.proof["console_evidence"] = original
        events = self.console_events()
        events[-1]["owner"] = "different report"
        self.rewrite_console(events)
        with self.assertRaisesRegex(cpu.CpuContinuationError, "CONSOLE_TERMINAL_REPORT_MISMATCH"):
            self.validate()

    def test_runtime_changes_only_the_effective_implementation_copy(self):
        continuation = self.bound()
        before = copy.deepcopy((self.original, continuation))
        effective = self.runtime(continuation)
        self.assertEqual((self.original, continuation), before)
        expected = {**self.original, "next_implementation_sha": self.green["implementation_sha"]}
        self.assertEqual(effective, expected)
        self.assertEqual(effective["controller_run_id"], self.controller)
        self.assertEqual(effective["parent_run_id"], 46162895881)
        self.assertIsNot(effective, self.original)

    def test_runtime_requires_claimed_new_controller_and_actual_worker(self):
        plan = self.bound()
        for key, value in (("state", "RETRY_ELIGIBLE"), ("worker_run_id", 0),
                           ("worker_run_id", self.worker), ("controller_run_id", self.controller)):
            with self.subTest(key=key, value=value):
                changed = {**plan, key: value}
                with self.assertRaisesRegex(cpu.CpuContinuationError, "DURABLE_EXECUTION_BINDING"):
                    self.runtime(changed)

    def test_runtime_rejects_changed_budget_signature_proof_and_original(self):
        original = self.bound()
        for field in ("runtime_budget_contract", "decision_key", "stop_proof_content_sha256",
                      "planned_technical_continuations", "unrecognized_override"):
            with self.subTest(field=field):
                plan = copy.deepcopy(original)
                if field == "runtime_budget_contract":
                    plan[field]["worker_timeout_seconds"] = 999
                elif field == "planned_technical_continuations":
                    plan[field] = True
                else:
                    plan[field] = "tampered"
                with self.assertRaisesRegex(cpu.CpuContinuationError, "CONTINUATION_PLAN_CHANGED"):
                    self.runtime(plan)
        self.original["after_script_sha256_by_platform"]["tiktok"] = "f" * 64
        with self.assertRaisesRegex(cpu.CpuContinuationError, "RUNTIME_ORIGINAL_PLAN_CHANGED"):
            self.runtime(original)


if __name__ == "__main__":
    unittest.main()
