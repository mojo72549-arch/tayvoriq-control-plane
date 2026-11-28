import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tayvoriq_editorial_recovery_plan as recovery


class EditorialAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.job = json.loads((ROOT / "tests/fixtures/tayvoriq_stuttgart_mietspiegel_2026.json").read_text())
        self.source = self.job["variants"]["youtube_shorts"]["text_package"]["source_context"]
        self.request = {"request_id": "telegram-3888-trend-2", "source_context": self.source,
                        "source_context_sha256": recovery.digest(self.source), "topic": self.job["topic"],
                        "target_duration": 35, "language": self.job["language"], "status": "DISPATCHED",
                        "approval_required_before_youtube_publish": True}
        self.controller, self.worker = 101, 202
        self.manifest = {"source_request_id": self.request["request_id"],
                         "source_context_sha256": self.request["source_context_sha256"],
                         "run_id": 101, "execution_run_id": 202, "implementation_sha": "a" * 40,
                         "quality_gates_weakened": False}
        for p, v in self.job["variants"].items():
            v["video_path"] = "short_youtube.mp4" if p == "youtube_shorts" else "short_tiktok.mp4"
            v["render"] = {"requested_duration_seconds": 35, "asset_report": [], "final_duration_seconds": 24.73}
        self.refresh()

    def refresh(self):
        documents = {"job.json": self.job, "source_context.resume.json": self.source}
        for p, v in self.job["variants"].items():
            documents[p + "/text_package.json"] = v["text_package"]
            # A real historical disagreement is explicitly stale metadata, not
            # permission to reject independently authenticated script evidence.
            documents[p + "/render_report.json"] = {**v["render"], "final_duration_seconds": 24.03}
        records, hashes = {}, {v["video_path"]: "e" * 64 for v in self.job["variants"].values()}
        for path, document in documents.items():
            raw = json.dumps(document, ensure_ascii=False, indent=2).encode()
            hashes[path] = hashlib.sha256(raw).hexdigest()
            records[path] = {"document": copy.deepcopy(document), "file_sha256": hashes[path],
                             "content_sha256": recovery.digest(document)}
        self.checkpoint = {**self.manifest, "files_sha256": hashes}
        self.report = {"editorial_checkpoint_evidence": {"schema": recovery.EVIDENCE_SCHEMA,
                       "proof_source": "verified-diagnostic-artifact", "quality_gates_weakened": False,
                       "files": records}}

    def defects(self):
        return recovery.editorial_defects(self.request, self.manifest, self.checkpoint, self.report,
                                         controller=self.controller, worker=self.worker)

    def plan(self):
        return recovery.editorial_repair_plan(self.request, self.manifest, self.checkpoint, self.report,
            controller=self.controller, worker=self.worker, artifact_id=303, next_implementation_sha="b" * 40)

    def test_original_missing_spoken_facts_are_proven_without_any_green_or_compiler(self):
        result = self.defects()
        self.assertEqual(set(result["defects"]), set(recovery.PLATFORMS))
        self.assertTrue(all(len(v["issues"]) == 3 for v in result["defects"].values()))
        self.assertTrue(all(v["old_duration_proof_accepted"] is False for v in result["metadata_defects"].values()))

    def test_new_plan_is_exact_single_attempt_and_invalidates_both_voices(self):
        plan = self.plan()
        self.assertEqual(plan["planned_attempts"], 1)
        self.assertFalse(plan["voice_reuse_allowed"])
        self.assertEqual(plan["checkpoint_content_sha256"], recovery.digest(self.checkpoint))
        self.assertEqual(set(plan["after_script_sha256_by_platform"]), set(recovery.PLATFORMS))
        for p in recovery.PLATFORMS:
            self.assertNotEqual(plan["before_script_sha256_by_platform"][p], plan["after_script_sha256_by_platform"][p])
        self.assertIn("platform_metadata", plan["required_invalidations"])
        self.assertEqual(plan["decision_key"], self.plan()["decision_key"])

    def test_optional_absence_does_not_break_other_recovery(self):
        self.report = {}
        self.assertIsNone(self.defects())
        self.assertIsNone(self.plan())

    def test_other_topic_profile_returns_none_with_valid_evidence(self):
        self.job["topic"] = self.request["topic"] = "SAP plant neues Rechenzentrum"
        self.source = {"sources": [{"url": "https://sap.com/news", "supports": "A source."}]}
        for p, variant in self.job["variants"].items():
            variant["text_package"].update(title=self.job["topic"], source_context=self.source)
        self.request.update(source_context=self.source, source_context_sha256=recovery.digest(self.source))
        self.manifest["source_context_sha256"] = self.request["source_context_sha256"]
        self.refresh()
        self.assertIsNone(self.defects())

    def test_corrupt_present_certificate_is_never_treated_as_absent(self):
        self.report["editorial_checkpoint_evidence"]["schema"] = "wrong"
        with self.assertRaisesRegex(recovery.EditorialEvidenceError, "SCHEMA_INVALID"):
            self.defects()

    def test_document_or_raw_hash_tampering_is_rejected(self):
        records = self.report["editorial_checkpoint_evidence"]["files"]
        records["job.json"]["document"]["target_duration"] = 60
        with self.assertRaisesRegex(recovery.EditorialEvidenceError, "DOCUMENT_HASH_MISMATCH"):
            self.defects()
        self.refresh()
        self.report["editorial_checkpoint_evidence"]["files"]["job.json"]["file_sha256"] = "f" * 64
        with self.assertRaisesRegex(recovery.EditorialEvidenceError, "DOCUMENT_HASH_MISMATCH"):
            self.defects()

    def test_different_current_controller_or_worker_cannot_reuse_parent_proof(self):
        for key in ("controller", "worker"):
            old = getattr(self, key)
            setattr(self, key, old + 1)
            with self.assertRaisesRegex(recovery.EditorialEvidenceError, "PARENT_IDENTITY_MISMATCH"):
                self.defects()
            setattr(self, key, old)

    def test_a_durable_prior_editorial_attempt_cannot_be_overwritten_by_visual_history(self):
        self.request["quality_recovery"] = {"repair_kind": "SINGLE_SCENE_CHECKPOINT_REPAIR"}
        self.request["quality_recovery_history"] = [{"repair_kind": recovery.EDITORIAL_RECOVERY}]
        with self.assertRaisesRegex(recovery.EditorialEvidenceError, "ATTEMPT_ALREADY_USED"):
            self.plan()

    def test_corrected_scripts_have_no_editorial_admission(self):
        from tayvoriq_spoken_claim_contract_v1 import compile_editorial_checkpoint
        compiled = compile_editorial_checkpoint(self.job)
        for p in recovery.PLATFORMS:
            self.job["variants"][p]["text_package"] = compiled["variants"][p]["text_package"]
        self.refresh()
        self.assertIsNone(self.defects())

    def test_conflicting_approved_source_fails_closed(self):
        self.source["sources"][1]["supports"] = self.source["sources"][1]["supports"].replace("6,1", "7,1")
        for variant in self.job["variants"].values():
            variant["text_package"]["source_context"] = self.source
        self.request["source_context_sha256"] = recovery.digest(self.source)
        self.manifest["source_context_sha256"] = self.request["source_context_sha256"]
        self.refresh()
        with self.assertRaisesRegex(recovery.EditorialEvidenceError, "SOURCE_CONTRACT_UNPROVABLE"):
            self.defects()


if __name__ == "__main__":
    unittest.main()
