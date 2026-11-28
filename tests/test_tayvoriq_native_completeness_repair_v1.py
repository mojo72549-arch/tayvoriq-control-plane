"""Genuine spent-take evidence; proposed future identities/Green are test values."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tayvoriq_native_completeness_repair_v1 as policy
import tayvoriq_calibrated_native_delivery_v1 as native

FIXTURE = Path(__file__).with_name("fixtures") / "tayvoriq_native_completeness_failure_46188944904.json"
NEW_IMPLEMENTATION = "1" * 40
NEW_WORKFLOW_PIN = "2" * 40
NEW_CONTROLLER = 46200001001
NEW_WORKER = 46200001002


def actual_fixture():
    return json.loads(FIXTURE.read_bytes())


def proposed_green(request, *, caller_file_sha="3" * 64):
    value = copy.deepcopy(request["calibrated_native_delivery"]["verified_green"])
    value.update(implementation_sha=NEW_IMPLEMENTATION, verification_run_id="46200000001",
        verification_policy_version=policy.POLICY_VERSION, native_speech_completeness_repair_verified=True,
        native_speech_completeness_contract_hashes=policy.completeness_contract_hashes(),
        native_speech_completeness_voice_profile=copy.deepcopy(policy.VOICE_PROFILE),
        native_speech_completeness_budget=copy.deepcopy(policy.RUNTIME_BUDGET_CONTRACT),
        native_speech_completeness_caller_guard_verified=True,
        native_speech_completeness_caller_file_sha256=caller_file_sha)
    return value


def proposed_worker_contract(*, caller_file_sha="3" * 64):
    return {"schema": policy.WORKER_SCHEMA, "reusable_workflow_pin": NEW_WORKFLOW_PIN,
        "workflow_file_sha256": caller_file_sha, "implementation_export_verified": True,
        "completeness_cli_verified": True}


def build(fixture, *, green=None, worker_contract=None):
    return policy.build_completeness_repair(fixture["request"], fixture["evidence"],
        proposed_green(fixture["request"]) if green is None else green,
        controller=policy.FAILED_CONTROLLER, worker=policy.FAILED_WORKER, worker_attempt=1,
        worker_contract=proposed_worker_contract() if worker_contract is None else worker_contract)


def bound_repair(fixture):
    value = build(fixture)
    value.update(state="DISPATCHED", controller_run_id=NEW_CONTROLLER, worker_run_id=NEW_WORKER)
    return value


def project(fixture, repair, **changes):
    options = dict(controller=NEW_CONTROLLER, worker=NEW_WORKER, implementation=NEW_IMPLEMENTATION,
        reusable_workflow_pin=NEW_WORKFLOW_PIN,
        bootstrap_continuation=fixture["request"]["calibrated_native_bootstrap_continuation"])
    options.update(changes)
    return policy.verify_runtime_completeness(fixture["request"]["editorial_recovery"],
        fixture["request"]["calibrated_native_delivery"], repair, **options)


class NativeCompletenessTests(unittest.TestCase):
    def setUp(self):
        self.actual = actual_fixture()

    def test_authentic_used_generation_and_qualified_diagnosis(self):
        before = copy.deepcopy(self.actual)
        facts = policy.validate_completeness_failure(self.actual["request"], self.actual["evidence"],
            controller=policy.FAILED_CONTROLLER, worker=policy.FAILED_WORKER, worker_attempt=1)
        self.assertEqual(policy.digest(self.actual["evidence"]), policy.PROOF_CONTENT_SHA256)
        self.assertEqual(facts["spent_parent_generation"]["native_take_generated_by_platform"],
                         {"youtube_shorts": 1, "tiktok": 0})
        self.assertFalse(facts["spent_parent_generation"]["unused_setup_budget_claimed"])
        self.assertFalse(facts["original_duration_passed"])
        self.assertFalse(facts["diagnostic_quality_approved"])
        self.assertEqual(facts["diagnostic_classification"], "incomplete_delivery_indicated_by_offline_asr")
        self.assertEqual(self.actual, before)

    def test_one_additional_take_preserves_all_five_claims_and_old_contracts(self):
        before = copy.deepcopy(self.actual)
        child = build(self.actual)
        self.assertTrue(child["additional_generation_authority"])
        self.assertEqual(child["planned_completeness_repairs"], 1)
        self.assertEqual(child["new_native_take_limit_by_platform"], {"youtube_shorts": 1, "tiktok": 1})
        self.assertEqual(child["maximum_generate_calls_per_native_take"], 3)
        self.assertEqual(child["runtime_budget_contract"], native.RUNTIME_BUDGET_CONTRACT)
        self.assertEqual(child["preserved_claims_content_sha256"], policy.PRESERVED_CONTENT_HASHES)
        self.assertEqual(len(native.SHARED_FILES), 6)
        self.assertNotIn(Path(policy.__file__).name, native.SHARED_FILES)
        self.assertEqual(self.actual, before)
        for name in policy.PRESERVED_FIELDS:
            self.assertEqual(policy.digest(self.actual["request"][name]), policy.PRESERVED_CONTENT_HASHES[name])

    def test_three_blocks_exactly_rejoin_each_approved_native_input(self):
        child = build(self.actual)
        lengths = {"youtube_shorts": [250, 243, 252], "tiktok": [250, 243, 245]}
        for platform, plan in child["block_plan_by_platform"].items():
            with self.subTest(platform=platform):
                self.assertEqual([row["character_count"] for row in plan["chunks"]], lengths[platform])
                self.assertEqual([row["word_count"] for row in plan["chunks"]], [33, 28, 34])
                self.assertEqual(" ".join(row["text"] for row in plan["chunks"]) + "\n", plan["input_text"])
                self.assertEqual(plan["worker_max_chars"], 300)
                self.assertEqual(plan["worker_max_chunks"], 3)
                self.assertEqual(plan["inter_chunk_pause_ms"], 0)
        self.assertEqual(child["block_plan_by_platform"]["youtube_shorts"]["input_file_sha256"],
                         policy.FAILED_INPUT_SHA256)

    def test_distinct_execution_does_not_relabel_original_chunk_one_claim(self):
        before = copy.deepcopy(self.actual)
        child = bound_repair(self.actual)
        result = project(self.actual, child)
        view = result["projected_delivery"]
        self.assertEqual(view["schema"], policy.EXECUTION_SCHEMA)
        self.assertEqual(view["repair_kind"], policy.KIND)
        self.assertEqual(view["original_calibrated_delivery"], self.actual["request"]["calibrated_native_delivery"])
        self.assertEqual(view["original_calibrated_delivery"]["voice_profile"]["chunk_count"], 1)
        self.assertEqual(view["voice_profile"]["chunk_count"], 3)
        self.assertEqual(view["calibrated_compiled_plan"], view["original_calibrated_delivery"]["calibrated_compiled_plan"])
        self.assertEqual(result["effective_plan"]["checkpoint_content_sha256"], child["checkpoint_content_sha256"])
        self.assertEqual(result["repair_binding"]["native_completeness_execution_content_sha256"], policy.digest(view))
        for platform, row in view["calibrated_compiled_plan"]["variants"].items():
            self.assertEqual(policy.profile_for_package(view, row["text_package"]), policy.VOICE_PROFILE)
        self.assertEqual(policy.verified_model_identity(view)["worker_sha256"], native.WORKER_SHA256)
        self.assertEqual(self.actual, before)
        with self.assertRaises(native.CalibratedNativeDeliveryError):
            native.profile_for_package(view, view["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"])

    def test_every_old_claim_is_immutable_and_no_existing_new_slot_can_reopen(self):
        for name in policy.PRESERVED_FIELDS:
            value = copy.deepcopy(self.actual)
            value["request"][name]["extra"] = "changed"
            with self.subTest(name=name), self.assertRaisesRegex(policy.NativeCompletenessError, "PRESERVED_CLAIMS_CHANGED"):
                build(value)
        for stored in (None, {}, {"state": "FAILED"}, {"state": "DISPATCHED"}):
            value = copy.deepcopy(self.actual)
            value["request"][policy.CLAIM_FIELD] = stored
            with self.subTest(stored=stored), self.assertRaisesRegex(policy.NativeCompletenessError, "ALREADY_USED"):
                build(value)
        self.actual["request"][policy.CLAIM_FIELD + "_history"] = []
        with self.assertRaisesRegex(policy.NativeCompletenessError, "ALREADY_USED"):
            build(self.actual)

    def test_duration_or_audio_absence_alone_never_authorizes(self):
        mutations = [lambda p: p.pop("offline_analysis"), lambda p: p.pop("raw_audio"),
                     lambda p: p["assessment"].update(complete_spoken_delivery_established=True),
                     lambda p: p["offline_analysis"].update(canonical_production_asr=True),
                     lambda p: p["input"].update(word_count=80),
                     lambda p: p["raw_audio"].update(file_sha256="0" * 64),
                     lambda p: p.update(worker_run_attempt=2),
                     lambda p: p.update(implementation_sha=NEW_IMPLEMENTATION)]
        for index, mutate in enumerate(mutations):
            value = copy.deepcopy(self.actual)
            mutate(value["evidence"])
            with self.subTest(index=index), self.assertRaisesRegex(policy.NativeCompletenessError, "PINNED_DIAGNOSTIC_CHANGED"):
                build(value)

    def test_old_or_incomplete_green_and_untested_caller_do_not_admit(self):
        self.assertIsNone(build(self.actual, green=self.actual["request"]["calibrated_native_delivery"]["verified_green"]))
        for key, replacement in (("implementation_sha", policy.FAILED_IMPLEMENTATION),
                ("native_speech_completeness_repair_verified", False),
                ("native_speech_completeness_caller_guard_verified", False),
                ("native_speech_completeness_contract_hashes", {}),
                ("native_speech_completeness_voice_profile", native.VOICE_PROFILE),
                ("native_speech_completeness_budget", {**policy.RUNTIME_BUDGET_CONTRACT, "maximum_takes": 2})):
            green = proposed_green(self.actual["request"])
            green[key] = replacement
            with self.subTest(key=key):
                self.assertIsNone(build(self.actual, green=green))
        with self.assertRaisesRegex(policy.NativeCompletenessError, "TESTED_CALLER_CHANGED"):
            build(self.actual, worker_contract=proposed_worker_contract(caller_file_sha="4" * 64))

    def test_current_failed_request_and_fresh_runtime_bindings_are_required(self):
        for key, replacement in (("source_context_sha256", "0" * 64), ("golden_path_run_id", NEW_CONTROLLER),
                                 ("request_id", "other"), ("approval_required_before_youtube_publish", False)):
            value = copy.deepcopy(self.actual)
            value["request"][key] = replacement
            with self.subTest(key=key), self.assertRaises(policy.NativeCompletenessError):
                build(value)
        child = bound_repair(self.actual)
        for changes in ({"controller": policy.FAILED_CONTROLLER}, {"worker": policy.FAILED_WORKER},
                        {"implementation": policy.FAILED_IMPLEMENTATION},
                        {"reusable_workflow_pin": policy.FAILED_REUSABLE_WORKFLOW_PIN}):
            with self.subTest(changes=changes), self.assertRaises(policy.NativeCompletenessError):
                project(self.actual, child, **changes)
        changed = copy.deepcopy(child)
        changed["worker_run_attempt"] = 2
        with self.assertRaisesRegex(policy.NativeCompletenessError, "FRESH_EXECUTION_REQUIRED"):
            project(self.actual, changed)

    def test_resealed_extra_take_or_changed_chunks_cannot_change_authority(self):
        for change in (lambda c: c.update(planned_completeness_repairs=2),
                       lambda c: c["runtime_budget_contract"].update(worker_timeout_seconds=600),
                       lambda c: c["block_plan_by_platform"]["youtube_shorts"]["chunks"][0].update(text="other"),
                       lambda c: c["voice_profile"].update(cfg_weight=0.47)):
            child = bound_repair(self.actual)
            change(child)
            child["decision_key"] = policy.digest({k: v for k, v in child.items()
                if k not in policy.BINDING_FIELDS | {"decision_key"}})
            with self.assertRaisesRegex(policy.NativeCompletenessError, "REPAIR_PLAN_CHANGED"):
                project(self.actual, child)

    def test_actual_offline_omissions_fail_and_future_complete_transcript_stays_strict(self):
        package = self.actual["request"]["calibrated_native_delivery"]["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
        text = package["editorial_spoken_text"]
        self.assertTrue(policy.evaluate_completeness_transcript(package, text)["passed"])
        for clause in (policy.METHODOLOGY_CLAUSE, policy.QUALIFICATION_CLAUSE, policy.ACTION_CLAUSE):
            for altered in (text.replace(clause, ""), text.replace(clause, "Nicht " + clause)):
                self.assertFalse(policy.evaluate_completeness_transcript(package, altered)["passed"])
        self.assertFalse(policy.evaluate_completeness_transcript(package, text.replace("brauchst.", "braucht."))["passed"])
        self.assertFalse(policy.evaluate_completeness_transcript(package, text.replace("vier Komma sechs", "vier Komma sieben"))["passed"])
        self.assertFalse(policy.evaluate_completeness_transcript(package, text.replace("Baujahr ", ""))["passed"])
        reordered = text.replace(policy.METHODOLOGY_CLAUSE, "").replace(policy.ACTION_CLAUSE,
            policy.ACTION_CLAUSE + " " + policy.METHODOLOGY_CLAUSE)
        self.assertFalse(policy.evaluate_completeness_transcript(package, reordered)["passed"])
        surface = text.replace("sechs Komma eins", "6,1").replace("elf Komma acht drei", "11,83")
        surface = surface.replace("vier Komma sechs", "4,6").replace("zweitausendsiebenundzwanzig", "2027")
        self.assertTrue(policy.evaluate_completeness_transcript(package, surface)["passed"])
        # The new ordered check tolerates typography, but never overrides a
        # stricter result from any unchanged legacy claim checker.
        typography = policy.evaluate_completeness_transcript(package, surface.replace("Nettokaltmiete", "Netto-Kaltmiete"))
        self.assertTrue(typography["complete_ordered_utterance"])
        self.assertFalse(typography["passed"])
        observed = self.actual["evidence"]["offline_analysis"]["reports"]["full_file"]["document"]["transcript"]
        report = policy.evaluate_completeness_transcript(package, observed)
        self.assertFalse(report["passed"])
        self.assertFalse(report["qualification_clause_present"])
        self.assertFalse(report["practical_action_clause_present"])

    def test_transport_stays_under_contents_limit_and_has_no_duplicate_parent_proof_in_claim(self):
        child = bound_repair(self.actual)
        request = copy.deepcopy(self.actual["request"])
        request[policy.CLAIM_FIELD] = child
        self.assertNotIn("rate_measurement_proof", child)
        self.assertNotIn("original_calibrated_delivery", child)
        self.assertLess(len(json.dumps(request, ensure_ascii=False).encode()), 1024 * 1024)
        self.assertLess(len(json.dumps(project(self.actual, child), ensure_ascii=False).encode()), 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
