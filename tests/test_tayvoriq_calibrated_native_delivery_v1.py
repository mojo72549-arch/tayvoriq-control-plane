"""Real archived measurement; synthetic future execution IDs only, no providers."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_calibrated_native_delivery_v1 as delivery
from tayvoriq_editorial_duration_v1 import enforce_native_duration

NEXT_CONTROLLER, NEXT_WORKER = 46179000001, 46179000002
NEXT_IMPLEMENTATION = "a" * 40


def fixture():
    # This checked-in fixture must contain the actual unprompted provider
    # transcript and authenticated archives. Missing proof is an error, not skip.
    value = json.loads((ROOT / "tests/fixtures/tayvoriq_native_rate_measurement_46177369454.json").read_text())
    request, proof = value["request"], value["proof"]
    green = {"schema": "tayvoriq-production-green-v1", "implementation_repository": delivery.STUDIO,
             "implementation_sha": NEXT_IMPLEMENTATION, "verification_run_id": "123456",
             "full_preflight_passed": True, "quality_gates_weakened": False,
             "calibrated_native_delivery_verified": True, "calibrated_native_voice_profile": copy.deepcopy(delivery.VOICE_PROFILE),
             "calibrated_native_delivery_budget": dict(delivery.RUNTIME_BUDGET_CONTRACT),
             "calibrated_native_delivery_contract_hashes": delivery.shared_contract_hashes()}
    return request, proof, green


def proposed(request, proof, green):
    return delivery.build_calibrated_native_delivery(request, proof, green,
        controller=delivery.FAILED_CONTROLLER, worker=delivery.FAILED_WORKER)


def dispatched():
    request, proof, green = fixture()
    operation = {**proposed(request, proof, green), "controller_run_id": NEXT_CONTROLLER,
                 "worker_run_id": NEXT_WORKER, "state": "DISPATCHED"}
    return request, proof, green, operation


class CalibratedDeliveryTests(unittest.TestCase):
    def test_genuine_rate_remains_failed_duration_and_revised_plan_is_independent(self):
        request, proof, green = fixture()
        before = copy.deepcopy(request)
        verified = delivery.validate_rate_measurement(proof, request)
        rate = verified["verified_rate"]
        self.assertEqual((rate["spoken_word_count"], rate["duration_seconds"]), (80, 30.32))
        self.assertEqual(rate["words_per_minute"], 80 * 60 / 30.32)
        self.assertFalse(rate["original_duration_passed"])
        self.assertFalse(rate["quality_approved"])
        self.assertEqual(verified["cta_resolution"]["status"], "CTA_CORROBORATED_BY_UNPROMPTED_LOCAL_ASR")
        self.assertEqual(verified["cta_resolution"]["observed_terminal_word"], "braucht")
        self.assertEqual(verified["cta_resolution"]["corroborated_terminal_word"], "brauchst")
        operation = proposed(request, proof, green)
        self.assertEqual(request, before)
        self.assertEqual(operation["repair_kind"], delivery.KIND)
        self.assertEqual(operation["original_plan_content_sha256"], delivery.digest(request["editorial_recovery"]))
        self.assertEqual(operation["before_script_sha256_by_platform"], request["editorial_recovery"]["after_script_sha256_by_platform"])
        for platform, row in operation["calibrated_compiled_plan"]["variants"].items():
            package = row["text_package"]
            self.assertEqual(package["source_context"], request["source_context"])
            self.assertEqual(package["editorial_duration_contract"]["word_count"], 95)
            self.assertNotEqual(operation["after_script_sha256_by_platform"][platform],
                                operation["before_script_sha256_by_platform"][platform])
            with self.assertRaisesRegex(ValueError, "NATIVE_DURATION_OUTSIDE_TARGET"):
                enforce_native_duration(package["editorial_duration_contract"], 30.32)

    def test_retained_inflection_is_planning_evidence_and_future_media_cta_stays_strict(self):
        from tayvoriq_calibrated_editorial_compiler_v1 import evaluate_calibrated_spoken_claims
        request, proof, green = fixture()
        original_report = copy.deepcopy(proof["transcript"]["document"])
        operation = proposed(request, proof, green)
        self.assertEqual(proof["transcript"]["document"], original_report)
        self.assertTrue(original_report["transcript"].endswith("Stuttgart braucht."))
        self.assertEqual(operation["rate_measurement_proof"]["transcript"], proof["transcript"])
        self.assertEqual(operation["rate_measurement_proof"]["cta_corroboration"], proof["cta_corroboration"])
        package = operation["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"]
        correct = package["editorial_spoken_text"]
        self.assertTrue(evaluate_calibrated_spoken_claims(package, correct)["passed"])
        self.assertTrue(correct.endswith("brauchst."))
        changed = correct[:-len("brauchst.")] + "braucht."
        result = evaluate_calibrated_spoken_claims(package, changed)
        self.assertFalse(result["passed"])
        self.assertIn("calibrated_spoken_platform_cta_missing", result["issues"])

    def test_only_the_exact_canonical_transcript_and_independent_evidence_qualify(self):
        changes = (
            lambda p: p.pop("cta_corroboration"),
            lambda p: p["cta_corroboration"].update(content_sha256="a" * 64),
            lambda p: p["cta_corroboration"]["document"].update(audio_mutated=True),
            lambda p: p["cta_corroboration"]["document"].update(quality_approved=True),
            lambda p: p["transcript"].update(provider="other"),
            lambda p: p["transcript"].update(prompt="expected text"),
            lambda p: p["transcript"].update(audio_sha256="a" * 64),
            lambda p: p["transcript"].update(file_sha256="a" * 64),
        )
        for index, change in enumerate(changes):
            request, proof, green = fixture()
            change(proof)
            with self.subTest(index=index), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)

    def test_rewriting_even_the_disputed_token_to_correct_spelling_is_not_authentic_evidence(self):
        for suffix in ("brauchst.", "brauch.", "benötigst.", ""):
            request, proof, green = fixture()
            record = proof["transcript"]
            record["document"]["transcript"] = record["document"]["transcript"][:-len("braucht.")] + suffix
            record["content_sha256"] = delivery.digest(record["document"])
            with self.subTest(suffix=suffix), self.assertRaisesRegex(delivery.CalibratedNativeDeliveryError,
                                                                   "NATIVE_PROFILE_CANONICAL_TRANSCRIPT_CHANGED"):
                proposed(request, proof, green)

    def test_unready_code_profile_budget_or_shared_contract_never_grants_operation(self):
        for mode in ("flag", "same_implementation", "profile", "budget", "shared_hash"):
            request, proof, green = fixture()
            if mode == "flag":
                green["calibrated_native_delivery_verified"] = False
            elif mode == "same_implementation":
                green["implementation_sha"] = delivery.FAILED_IMPLEMENTATION
            elif mode == "profile":
                green["calibrated_native_voice_profile"]["cfg_weight"] = .47
            elif mode == "budget":
                green["calibrated_native_delivery_budget"]["maximum_takes"] = 2
            else:
                green["calibrated_native_delivery_contract_hashes"][delivery.SHARED_FILES[-1]] = "0" * 64
            with self.subTest(mode=mode):
                self.assertIsNone(proposed(request, proof, green))

    def test_each_consumed_record_and_current_execution_are_bound(self):
        for key in (*delivery.CLAIM_FIELDS, "golden_path_run_id", "source_context_sha256"):
            request, proof, green = fixture()
            if key in delivery.CLAIM_FIELDS:
                request[key]["decision_key"] = "0" * 64
            elif key == "golden_path_run_id":
                request[key] += 1
            else:
                request[key] = "0" * 64
            with self.subTest(key=key), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)

    def test_raw_measurement_cannot_be_relabelled_as_duration_or_quality_pass(self):
        for key in ("original_duration_passed", "quality_approved"):
            request, proof, green = fixture()
            proof[key] = True
            with self.subTest(key=key), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)
        for field, value in (("duration_seconds", 35.0), ("words_per_minute", 132.0), ("spoken_word_count", 95)):
            request, proof, green = fixture()
            proof["measurement"][field] = value
            with self.subTest(field=field), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)

    def test_prompted_incomplete_low_similarity_or_foreign_audio_transcript_rejects(self):
        for mode in ("prompt", "audio", "similarity", "nan", "claim", "cta", "provider_calls"):
            request, proof, green = fixture()
            record = proof["transcript"]
            if mode == "prompt":
                record["prompt"] = "expected narration"
            elif mode == "audio":
                record["audio_sha256"] = "0" * 64
            else:
                doc = record["document"]
                if mode in {"similarity", "nan"}:
                    doc["similarity"] = .94 if mode == "similarity" else float("nan")
                elif mode == "provider_calls":
                    doc["provider_calls"] = 2
                elif mode == "claim":
                    doc["transcript"] = "Abonniere diesen Kanal für die Zahlen, die du beim Wohnungsvergleich in Stuttgart brauchst."
                else:
                    doc["transcript"] = doc["transcript"].split("Abonniere", 1)[0]
                if mode != "nan":
                    record["content_sha256"] = delivery.digest(doc)
            with self.subTest(mode=mode), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)

    def test_missing_or_changed_artifact_documents_fail_with_typed_reason(self):
        for mode in ("missing_job", "job_hash", "old_plan", "worker_attempt", "bad_runtime"):
            request, proof, green = fixture()
            if mode == "missing_job":
                proof.pop("checkpoint_job")
            elif mode == "job_hash":
                proof["checkpoint_job"]["file_sha256"] = "0" * 64
            elif mode == "old_plan":
                proof["failed_execution"]["files"][delivery.FAILED_FILES[2]]["document"]["topic"] = "other"
            elif mode == "worker_attempt":
                proof["failed_execution"]["worker_run_attempt"] = 2
            else:
                record = proof["calibration"]["files"]["diagnostic-manifest.json"]
                record["document"]["runtime_before"] = []
                record["content_sha256"] = delivery.digest(record["document"])
            with self.subTest(mode=mode), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                proposed(request, proof, green)

    def test_one_new_delivery_has_separate_durable_authority(self):
        request, proof, green, operation = dispatched()
        request["calibrated_native_delivery"] = operation
        with self.assertRaisesRegex(delivery.CalibratedNativeDeliveryError, "ALREADY_USED"):
            proposed(request, proof, green)
        request.pop("calibrated_native_delivery")
        request["calibrated_native_delivery_history"] = [operation]
        with self.assertRaisesRegex(delivery.CalibratedNativeDeliveryError, "ALREADY_USED"):
            proposed(request, proof, green)

    def test_runtime_gets_new_plan_without_changing_historical_plan(self):
        request, _, _, operation = dispatched()
        original = request["editorial_recovery"]
        before = copy.deepcopy(original)
        effective = delivery.verify_runtime_delivery(original, operation, controller=NEXT_CONTROLLER,
            worker=NEXT_WORKER, implementation=NEXT_IMPLEMENTATION)
        self.assertEqual(original, before)
        self.assertEqual(effective["repair_kind"], delivery.KIND)
        self.assertEqual(effective["controller_run_id"], NEXT_CONTROLLER)
        self.assertEqual(effective["checkpoint_content_sha256"], original["checkpoint_content_sha256"])
        self.assertEqual(effective["parent_run_id"], original["parent_run_id"])
        self.assertNotEqual(effective["compiled_plan_sha256"], original["compiled_plan_sha256"])
        self.assertEqual(effective["original_compiled_plan_sha256"], original["compiled_plan_sha256"])
        for row in operation["calibrated_compiled_plan"]["variants"].values():
            self.assertEqual(delivery.profile_for_package(operation, row["text_package"]), delivery.VOICE_PROFILE)
        model = delivery.verified_model_identity(operation)
        self.assertEqual(model["worker_sha256"], delivery.WORKER_SHA256)
        self.assertEqual(model["model_hashes"], delivery.MODEL_HASHES)

    def test_runtime_rejects_old_package_metadata_only_profile_and_rebound_execution(self):
        request, proof, _, operation = dispatched()
        package = proof["calibration"]["files"]["baseline/youtube_shorts/text_package.json"]["document"]
        with self.assertRaises(delivery.CalibratedNativeDeliveryError):
            delivery.profile_for_package(operation, package)
        with self.assertRaises(delivery.CalibratedNativeDeliveryError):
            delivery.profile_for_package({"voice_profile": delivery.VOICE_PROFILE}, package)
        for change in ({"controller_run_id": delivery.FAILED_CONTROLLER}, {"worker_run_id": delivery.FAILED_WORKER},
                       {"worker_run_id": 0}, {"state": "RETRY_ELIGIBLE"}, {"decision_key": "0" * 64}):
            with self.subTest(change=change), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                delivery.verify_runtime_delivery(request["editorial_recovery"], {**operation, **change},
                    controller=NEXT_CONTROLLER, worker=NEXT_WORKER, implementation=NEXT_IMPLEMENTATION)


if __name__ == "__main__":
    unittest.main()
