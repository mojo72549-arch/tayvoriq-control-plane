"""Actual dual-ASR observations; corruptions must never grant a planning proof."""
import copy
import hashlib
import json
from pathlib import Path
import unittest

from test_tayvoriq_calibrated_native_delivery_v1 import delivery, fixture


def rehash(record):
    raw = (json.dumps(record["document"], ensure_ascii=False, indent=2) + "\n").encode()
    record["file_sha256"] = hashlib.sha256(raw).hexdigest()
    record["content_sha256"] = delivery.digest(record["document"])


class LocalCtaCorroborationTests(unittest.TestCase):
    def reject_local(self, edit):
        request, proof, _ = fixture()
        record = proof["cta_corroboration"]
        edit(record["document"])
        rehash(record)
        with self.assertRaises(delivery.CalibratedNativeDeliveryError):
            delivery.validate_rate_measurement(proof, request)

    def test_genuine_independent_measurement_preserves_primary_and_duration_failure(self):
        request, proof, _ = fixture()
        before = copy.deepcopy(proof)
        result = delivery.validate_rate_measurement(proof, request)
        self.assertEqual(proof, before)
        self.assertEqual(result["cta_resolution"]["status"], "CTA_CORROBORATED_BY_UNPROMPTED_LOCAL_ASR")
        self.assertTrue(proof["transcript"]["document"]["transcript"].endswith("Stuttgart braucht."))
        self.assertTrue(proof["cta_corroboration"]["document"]["transcript"].endswith("Stuttgart brauchst."))
        self.assertFalse(result["verified_rate"]["original_duration_passed"])
        self.assertFalse(result["verified_rate"]["quality_approved"])
        runner = Path(delivery.__file__).with_name("tayvoriq_local_cta_corroboration_v1.py")
        self.assertEqual(hashlib.sha256(runner.read_bytes()).hexdigest(), delivery.LOCAL_CTA_RUNNER_SHA256)

    def test_absent_or_tampered_evidence_is_not_an_implicit_fallback(self):
        for mode in ("missing", "digest"):
            request, proof, _ = fixture()
            if mode == "missing":
                proof.pop("cta_corroboration")
            else:
                proof["cta_corroboration"]["content_sha256"] = "0" * 64
            with self.subTest(mode=mode), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                delivery.validate_rate_measurement(proof, request)

    def test_rehashed_primary_correction_cannot_bypass_independent_evidence(self):
        request, proof, _ = fixture()
        primary = proof["transcript"]
        corrected = primary["document"]["transcript"].replace("Stuttgart braucht.", "Stuttgart brauchst.")
        primary["document"]["transcript"] = corrected
        primary["document"]["provider_response"]["text"] = corrected
        rehash(primary)
        proof.pop("cta_corroboration")
        with self.assertRaisesRegex(delivery.CalibratedNativeDeliveryError,
                                    "NATIVE_PROFILE_CANONICAL_TRANSCRIPT_CHANGED"):
            delivery.validate_rate_measurement(proof, request)

    def test_source_media_model_runner_and_prompt_provenance_cannot_change(self):
        changes = {"raw_audio_sha256": "0" * 64, "source_context_sha256": "0" * 64,
            "primary_report_file_sha256": "0" * 64, "primary_report_content_sha256": "0" * 64,
            "request_id": "other", "calibration_run_id": 1, "audio_duration_seconds": 35,
            "model_revision": "0" * 40, "model_hashes": {}, "runner_sha256": "0" * 64,
            "faster_whisper_version": "other", "expected_script_prompt_used": True,
            "provider_calls": 1, "offline": False, "audio_mutated": True, "quality_approved": True}
        for field, value in changes.items():
            with self.subTest(field=field):
                self.reject_local(lambda doc: doc.update({field: value}))
        self.reject_local(lambda doc: doc["decoder"].update({"initial_prompt": "Stuttgart brauchst"}))

    def test_shortened_cta_and_missing_word_are_rejected_even_with_rehashed_report(self):
        def truncated(doc):
            doc["segments"][-1]["text"] = doc["segments"][-1]["text"].replace(" brauchst.", ".")
            doc["segments"][-1]["words"].pop()
            doc["transcript"] = " ".join(row["text"].strip() for row in doc["segments"])
        self.reject_local(truncated)
        self.reject_local(lambda doc: doc["segments"][-1]["words"].pop())

    def test_invalid_word_or_segment_times_and_low_confidence_are_rejected(self):
        changes = [("start", -1), ("end", 31), ("probability", .79), ("probability", 1.01)]
        for key, value in changes:
            with self.subTest(key=key, value=value):
                self.reject_local(lambda doc: doc["segments"][-1]["words"][-1].update({key: value}))
        self.reject_local(lambda doc: doc["segments"][-1].update({"start": 0}))
        self.reject_local(lambda doc: doc["segments"][-1].update({"end": 31}))
        self.reject_local(lambda doc: doc["segments"][-1].update({"avg_logprob": -.76}))
        self.reject_local(lambda doc: doc["segments"][-1].update({"no_speech_prob": .61}))

    def test_secondary_number_negation_or_different_statement_cannot_corroborate(self):
        for old, new in (("6,1", "6,2"), ("stieg", "stieg nicht"), ("Stadt", "Firma")):
            def edit(doc):
                for row in doc["segments"]:
                    row["text"] = row["text"].replace(old, new)
                doc["transcript"] = " ".join(row["text"].strip() for row in doc["segments"])
            with self.subTest(old=old, new=new):
                self.reject_local(edit)

    def test_primary_fact_error_negation_truncation_or_other_word_never_resolves(self):
        for old, new in (("6,1", "6,2"), ("stieg", "stieg nicht"), ("Stadt", "Firma"),
                         (" braucht.", "."), (" braucht.", " brauchte.")):
            request, proof, _ = fixture()
            primary = proof["transcript"]
            primary["document"]["transcript"] = primary["document"]["transcript"].replace(old, new)
            rehash(primary)
            corroboration = proof["cta_corroboration"]
            corroboration["document"]["primary_report_content_sha256"] = primary["content_sha256"]
            corroboration["document"]["primary_report_file_sha256"] = primary["file_sha256"]
            rehash(corroboration)
            with self.subTest(old=old, new=new), self.assertRaises(delivery.CalibratedNativeDeliveryError):
                delivery.validate_rate_measurement(proof, request)


if __name__ == "__main__":
    unittest.main()
