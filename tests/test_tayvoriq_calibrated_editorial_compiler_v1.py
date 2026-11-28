import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_calibrated_editorial_compiler_v1 as calibrated
import tayvoriq_spoken_claim_contract_v1 as legacy
from tayvoriq_editorial_duration_v1 import duration_plan, enforce_native_duration


class CalibratedCompilerTests(unittest.TestCase):
    def setUp(self):
        self.job = json.loads((ROOT / "tests/fixtures/tayvoriq_stuttgart_mietspiegel_2026.json").read_text())
        self.old = legacy.compile_editorial_checkpoint(self.job)
        self.rate = {"schema": "tayvoriq-verified-native-rate-v1", "measurement_proof_sha256": "f" * 64,
            "calibration_run_id": 46177369454, "raw_audio_sha256": "dd823eb8d31c437b2c9f6c10ccc873c52fd3548ba9bb72bdfb72c112b508785d",
            "spoken_text_sha256": legacy.sha256(self.old["variants"]["youtube_shorts"]["text_package"]["editorial_spoken_text"]),
            "spoken_word_count": 80, "duration_seconds": 30.32, "words_per_minute": 80 * 60 / 30.32,
            "voice_profile_id": calibrated.PROFILE_ID, "planning_only": True,
            "original_duration_passed": False, "quality_approved": False}

    def compile(self):
        return calibrated.compile_calibrated_editorial_checkpoint(self.job, self.rate)

    def test_only_two_approved_additions_and_all_narration_sources_agree(self):
        before = copy.deepcopy(self.job)
        result = self.compile()
        self.assertEqual(self.job, before)
        self.assertEqual(result["original_compiled_plan_sha256"], legacy.sha256(self.old))
        self.assertEqual(result["before_script_sha256_by_platform"], self.old["after_script_sha256_by_platform"])
        for platform, row in result["variants"].items():
            package = row["text_package"]
            old = self.old["variants"][platform]["text_package"]
            restored = package["script"].replace(" " + calibrated.QUESTION, "", 1).replace(" " + calibrated.AFFECTED, "", 1)
            self.assertEqual(restored, old["script"])
            self.assertEqual(package["source_context"], old["source_context"])
            self.assertEqual(package["editorial_duration_contract"]["word_count"], 95)
            self.assertEqual(package["caption_source_text"], package["script"])
            self.assertEqual(" ".join(item["spoken_text"] for item in package["semantic_blocks"]), package["script"])
            self.assertEqual(" ".join(item["spoken_chunk"] for item in package["storyboard"]), package["script"])
            self.assertEqual([s["visual_query"] for s in package["scenes"]], [s["visual_query"] for s in old["scenes"]])
            self.assertEqual(package["hook"], old["hook"])
            self.assertEqual(package["cta"], old["cta"])
            self.assertIn(package["script"], package["youtube_metadata"]["description"])
            self.assertTrue(row["quality_report"]["passed"])
            self.assertEqual(row["quality_report"]["evidence_stage"], "text_preflight_only")

    def test_rate_never_changes_legacy_budget_or_real_duration_gate(self):
        package = self.compile()["variants"]["youtube_shorts"]["text_package"]
        duration = package["editorial_duration_contract"]
        self.assertEqual((duration["minimum_duration_seconds"], duration["maximum_duration_seconds"]), (30.8, 39.2))
        with self.assertRaisesRegex(ValueError, "NATIVE_DURATION_OUTSIDE_TARGET"):
            enforce_native_duration(duration, 30.32)
        self.assertEqual(duration_plan(35, package["editorial_spoken_text"])["estimated_wpm"], 132)
        self.assertEqual(legacy.compile_editorial_checkpoint(self.job), self.old)

    def test_changed_measurement_or_approved_source_is_rejected(self):
        for key, value in (("quality_approved", True), ("original_duration_passed", True),
                ("words_per_minute", 132), ("words_per_minute", float("nan")), ("spoken_text_sha256", "a" * 64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                rate = {**self.rate, key: value}
                calibrated.compile_calibrated_editorial_checkpoint(self.job, rate)
        self.job["variants"]["youtube_shorts"]["text_package"]["source_context"]["fallback_editorial_answers"]["who_is_affected"] = "Alle Wohnungen."
        with self.assertRaises((ValueError, RuntimeError)):
            self.compile()

    def test_actual_spoken_scope_and_cta_are_mandatory_even_with_all_numbers(self):
        package = self.compile()["variants"]["youtube_shorts"]["text_package"]
        spoken = package["editorial_spoken_text"]
        self.assertTrue(calibrated.evaluate_calibrated_spoken_claims(package, spoken.upper())["passed"])
        for missing in (calibrated.AFFECTED, "frei finanzierter", package["cta"], calibrated.QUESTION):
            with self.subTest(missing=missing):
                report = calibrated.evaluate_calibrated_spoken_claims(package, spoken.replace(missing, ""))
                self.assertFalse(report["passed"])
        self.assertTrue(calibrated.evaluate_calibrated_spoken_claims(package,
            spoken.replace("frei finanzierter", "freifinanzierter"))["passed"])
        self.assertTrue(calibrated.evaluate_calibrated_spoken_claims(package,
            spoken.replace("frei finanzierter", "frei-finanzierter"))["passed"])
        self.assertFalse(calibrated.evaluate_calibrated_spoken_claims(package,
            spoken.replace("Betroffen sind", "Unbetroffen sind"))["passed"])
        changed = copy.deepcopy(package); changed["caption_source_text"] = "Old80-word content."
        self.assertFalse(calibrated.build_calibrated_editorial_quality_report(changed)["passed"])

    def test_existing_tiktok_spoken_prefix_keeps_the_full_cta_requirement(self):
        package = self.compile()["variants"]["tiktok"]["text_package"]
        spoken = package["editorial_spoken_text"].replace("Folge diesem Kanal ", "Folge dem Kanal ")
        report = calibrated.evaluate_calibrated_spoken_claims(package, spoken)
        self.assertTrue(report["passed"])
        self.assertTrue(report["matched_spoken_cta"].startswith("Folge dem Kanal "))
        for changed in (spoken.replace("Stuttgart brauchst", ""), spoken.replace("Folge dem Kanal", "Kaufe mein Buch")):
            self.assertFalse(calibrated.evaluate_calibrated_spoken_claims(package, changed)["passed"])

    def test_negated_affected_scope_is_not_coverage_even_with_all_other_words(self):
        for row in self.compile()["variants"].values():
            package = row["text_package"]
            spoken = package["editorial_spoken_text"]
            for changed in (spoken.replace("Betroffen sind", "Nicht betroffen sind"),
                    spoken.replace("Betroffen sind", "Nicht: betroffen sind"),
                    spoken.replace("Betroffen sind", "Keinesfalls betroffen sind"),
                    spoken.replace(calibrated.AFFECTED, calibrated.AFFECTED[:-1] + " jedoch nicht.")):
                with self.subTest(platform=package["platform"], text=changed):
                    report = calibrated.evaluate_calibrated_spoken_claims(package, changed)
                    self.assertFalse(report["passed"])
                    self.assertFalse(report["affected_scope_present"])
                    self.assertTrue(report["affected_scope_negated"])
                    self.assertIn("calibrated_spoken_affected_scope_negated", report["issues"])


if __name__ == "__main__":
    unittest.main()
