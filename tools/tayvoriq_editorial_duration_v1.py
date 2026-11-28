"""Measured native narration for an authenticated editorial checkpoint package.

This policy is deliberately separate from legacy short/checkpoint segment modes.
It never pads a short take or changes its speed to manufacture the target length.
The request-bound compiler owns supported content; measured audio owns duration.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

SCHEMA = "tayvoriq-native-editorial-duration-v1"
PACKAGE_VERSION = "native-source-bound-editorial-checkpoint-v1"
COMPILER_VERSION = "stuttgart-mietspiegel-source-compiler-v1"
PLATFORMS = {"youtube_shorts", "tiktok"}
MAX_MASTERING_DRIFT_SECONDS = 0.35
NATIVE_WORKER_SECONDS = 360
NATIVE_MAXIMUM_TAKES = 2
NATIVE_VOICE_PHASE_SECONDS = 720
NATIVE_COMBINED_VOICE_SECONDS = 1440
NATIVE_CONTROLLER_SECONDS = 2160
NATIVE_FINAL_STAGE_RESERVE_SECONDS = 720
NATIVE_CLEANUP_SECONDS = 15
_NATIVE_FILTERS = (
    "highpass=f=70,lowpass=f=15000,"
    "acompressor=threshold=-18dB:ratio=2.2:attack=15:release=180,"
    "loudnorm=I=-16:TP=-1.5:LRA=9"
)


class NativeDurationError(ValueError):
    """The source-bound take needs a content correction, never time fitting."""


class _NativeVoiceDeadline(BaseException):
    """Unwind provider/retry catches before converting to an ordinary stop."""


@contextmanager
def _native_voice_deadline(seconds: float):
    if (not hasattr(signal, "setitimer")
            or threading.current_thread() is not threading.main_thread()):
        raise NativeDurationError("NATIVE_CPU_DEADLINE_UNAVAILABLE")
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    if previous_timer[0] > 0:
        raise NativeDurationError("NATIVE_CPU_DEADLINE_ALREADY_ACTIVE")
    previous_handler = signal.getsignal(signal.SIGALRM)

    def expired(_signum, _frame):
        raise _NativeVoiceDeadline("NATIVE_CPU_VOICE_PHASE_BUDGET_EXCEEDED")

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)


class NativeCpuBudget:
    """One run's measured voice allowance, including setup, mastering and ASR."""

    def __init__(self, *, started_at=None, clock=time.monotonic, native_delivery=None):
        self.clock = clock
        self.started_at = clock() if started_at is None else started_at
        self.voice_seconds = 0.0
        self.platforms = set()
        self.worker_seconds = NATIVE_WORKER_SECONDS
        self.maximum_takes = NATIVE_MAXIMUM_TAKES
        self.delivery_content_sha256 = None
        if native_delivery is not None:
            from tayvoriq_calibrated_native_delivery_v1 import profile_for_package, RUNTIME_BUDGET_CONTRACT
            profile_for_package(native_delivery,
                native_delivery["calibrated_compiled_plan"]["variants"]["youtube_shorts"]["text_package"])
            self.worker_seconds = RUNTIME_BUDGET_CONTRACT["worker_timeout_seconds"]
            self.maximum_takes = RUNTIME_BUDGET_CONTRACT["maximum_takes"]
            self.delivery_content_sha256 = _sha(native_delivery)

    @contextmanager
    def voice_phase(self, platform):
        if platform not in PLATFORMS or platform in self.platforms:
            raise NativeDurationError("NATIVE_CPU_PLATFORM_ALREADY_USED_OR_INVALID")
        started = self.clock()
        elapsed = _finite(started - self.started_at, "controller_elapsed")
        if elapsed < 0:
            raise NativeDurationError("NATIVE_CPU_CLOCK_INVALID")
        allowance = min(NATIVE_VOICE_PHASE_SECONDS,
                        NATIVE_COMBINED_VOICE_SECONDS - self.voice_seconds,
                        NATIVE_CONTROLLER_SECONDS - elapsed - NATIVE_FINAL_STAGE_RESERVE_SECONDS)
        if allowance <= NATIVE_CLEANUP_SECONDS:
            raise NativeDurationError("NATIVE_CPU_FINAL_STAGE_RESERVE_REQUIRED")
        self.platforms.add(platform)
        evidence = {"schema": "tayvoriq-native-editorial-cpu-budget-v1", "platform": platform,
                    "worker_timeout_seconds": self.worker_seconds, "maximum_takes": self.maximum_takes,
                    "voice_phase_budget_seconds": allowance,
                    "combined_voice_budget_seconds": NATIVE_COMBINED_VOICE_SECONDS,
                    "controller_budget_seconds": NATIVE_CONTROLLER_SECONDS,
                    "final_stage_reserve_seconds": NATIVE_FINAL_STAGE_RESERVE_SECONDS,
                    "cleanup_reserve_seconds": NATIVE_CLEANUP_SECONDS,
                    "passed": False, "quality_gates_weakened": False}
        try:
            # V26 has up to 13 seconds of process-group cleanup after cancellation.
            with _native_voice_deadline(allowance - NATIVE_CLEANUP_SECONDS):
                yield evidence
            if self.clock() - started > allowance:
                raise NativeDurationError("NATIVE_CPU_VOICE_PHASE_BUDGET_EXCEEDED")
            evidence["passed"] = True
        except _NativeVoiceDeadline as error:
            raise NativeDurationError(str(error)) from error
        finally:
            used = max(0.0, self.clock() - started)
            self.voice_seconds += used
            evidence.update(voice_phase_seconds=round(used, 6),
                            combined_voice_seconds=round(self.voice_seconds, 6),
                            remaining_controller_seconds=round(
                                NATIVE_CONTROLLER_SECONDS - (self.clock() - self.started_at), 6))


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _sha(value: Any) -> str:
    raw = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise NativeDurationError("NATIVE_DURATION_INVALID:" + name)
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise NativeDurationError("NATIVE_DURATION_INVALID:" + name) from error
    if not math.isfinite(number):
        raise NativeDurationError("NATIVE_DURATION_INVALID:" + name)
    return number


def _bounds(target_duration: Any) -> tuple[float, float, float, float]:
    target = _finite(target_duration, "target")
    if not 25.0 <= target <= 65.0:
        raise NativeDurationError("NATIVE_DURATION_TARGET_OUTSIDE_PRODUCTION_LIMITS")
    # Preserve the existing core final-export tolerance and production mix limits.
    tolerance = max(1.5, target * 0.12)
    return target, tolerance, max(25.0, target - tolerance), min(65.0, target + tolerance)


def duration_plan(target_duration: Any, spoken_text: str, *,
                  estimated_wpm: float = 132.0, tail_padding: float = 0.0) -> dict[str, Any]:
    target, tolerance, minimum, maximum = _bounds(target_duration)
    rate = _finite(estimated_wpm, "estimated_wpm")
    if not 95.0 <= rate <= 180.0:
        raise NativeDurationError("NATIVE_DURATION_INVALID:estimated_wpm")
    if _finite(tail_padding, "tail_padding") != 0.0:
        raise NativeDurationError("NATIVE_DURATION_SILENCE_PADDING_FORBIDDEN")
    text = _clean(spoken_text)
    if not text:
        raise NativeDurationError("NATIVE_DURATION_SPOKEN_TEXT_MISSING")
    count = len(re.findall(r"\b[\wÄÖÜäöüß'-]+\b", text, flags=re.UNICODE))
    nominal = target * rate / 60.0
    low, high = max(1, round(nominal * 0.90)), math.ceil(nominal * 1.10)
    return {
        "schema": SCHEMA, "target_duration_seconds": target,
        "tolerance_seconds": round(tolerance, 6),
        "minimum_duration_seconds": round(minimum, 6),
        "maximum_duration_seconds": round(maximum, 6),
        "estimated_wpm": rate, "target_words": round(nominal),
        "minimum_words": low, "maximum_words": high, "word_count": count,
        "word_budget_passed": low <= count <= high,
        "spoken_text_sha256": _sha(text), "tail_padding_seconds": 0.0,
        "speed_factor": 1.0, "pitch_factor": 1.0,
        "quality_gates_weakened": False,
    }


def enforce_native_duration(plan: dict[str, Any], measured_seconds: Any, *,
                            stage: str = "voice") -> dict[str, Any]:
    if not isinstance(plan, dict) or plan.get("schema") != SCHEMA:
        raise NativeDurationError("NATIVE_DURATION_CONTRACT_MISSING")
    target, _, lower_bound, upper_bound = _bounds(plan.get("target_duration_seconds"))
    low = _finite(plan.get("minimum_duration_seconds"), "minimum")
    high = _finite(plan.get("maximum_duration_seconds"), "maximum")
    if (low < lower_bound or high > upper_bound or not low <= target <= high
            or plan.get("tail_padding_seconds") != 0.0
            or plan.get("speed_factor") != 1.0 or plan.get("pitch_factor") != 1.0
            or plan.get("quality_gates_weakened") is not False):
        raise NativeDurationError("NATIVE_DURATION_CONTRACT_WEAKENED")
    measured = _finite(measured_seconds, stage)
    if not low <= measured <= high:
        raise NativeDurationError(
            f"NATIVE_DURATION_OUTSIDE_TARGET:{stage}:{measured:.6f}:expected={low:.6f}..{high:.6f}")
    return {"passed": True, "stage": stage, "measured_seconds": measured,
            "minimum_seconds": low, "maximum_seconds": high,
            "target_seconds": target, "quality_gates_weakened": False}


def _verified_package(package: dict[str, Any], *, native_delivery=None) -> tuple[dict[str, Any], str]:
    from tayvoriq_spoken_claim_contract_v1 import derive_contract, evaluate_spoken_claims, spoken_text

    contract = package.get("editorial_checkpoint_contract") or {}
    script = _clean(package.get("script"))
    source = package.get("source_context")
    topic = _clean(package.get("topic") or package.get("title"))
    platform = package.get("platform")
    version, compiler, rate = PACKAGE_VERSION, COMPILER_VERSION, 132.0
    if native_delivery is not None:
        from tayvoriq_calibrated_native_delivery_v1 import profile_for_package
        from tayvoriq_calibrated_editorial_compiler_v1 import PACKAGE_VERSION as calibrated_version
        from tayvoriq_calibrated_editorial_compiler_v1 import COMPILER_VERSION as calibrated_compiler
        profile_for_package(native_delivery, package)
        from tayvoriq_calibrated_editorial_compiler_v1 import evaluate_calibrated_spoken_claims
        evaluate_spoken_claims = evaluate_calibrated_spoken_claims
        version, compiler = calibrated_version, calibrated_compiler
        rate = package["editorial_duration_contract"]["estimated_wpm"]
    if (not isinstance(source, dict) or not isinstance(contract, dict)
            or contract.get("version") != version
            or contract.get("compiler_version") != compiler
            or platform not in PLATFORMS):
        raise NativeDurationError("NATIVE_EDITORIAL_PACKAGE_UNVERIFIED")
    spoken = _clean(spoken_text(script))
    plan = duration_plan(package.get("target_duration"), spoken, estimated_wpm=rate)
    claims = derive_contract(source, topic)
    expected = {
        "topic": topic, "platform": platform,
        "target_duration_seconds": plan["target_duration_seconds"],
        "source_context_sha256": _sha(source), "script_sha256": _sha(script),
        "spoken_text_sha256": _sha(spoken), "claims_sha256": _sha(claims),
        "duration_contract_sha256": _sha(plan),
    }
    if (any(contract.get(key) != value for key, value in expected.items())
            or not re.fullmatch(r"[a-f0-9]{64}", str(contract.get("before_script_sha256") or ""))
            or package.get("editorial_spoken_text") != spoken
            or package.get("editorial_duration_contract") != plan):
        raise NativeDurationError("NATIVE_EDITORIAL_PACKAGE_BINDING_MISMATCH")
    if not plan["word_budget_passed"]:
        raise NativeDurationError("NATIVE_EDITORIAL_SPOKEN_WORD_BUDGET_FAILED")
    for text in (script, spoken):
        report = evaluate_spoken_claims(package, text=text)
        if not report.get("applicable") or report.get("passed") is not True:
            raise NativeDurationError("NATIVE_EDITORIAL_REQUIRED_CLAIM_MISSING")
    return plan, spoken


def _probe(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise NativeDurationError("NATIVE_DURATION_MEDIA_MISSING:" + path.name)
    try:
        output = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,duration,sample_rate,channels",
            "-of", "json", str(path)], timeout=30, stderr=subprocess.PIPE)
        value = json.loads(output)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise NativeDurationError("NATIVE_DURATION_PROBE_FAILED:" + path.name) from error
    if not isinstance(value, dict):
        raise NativeDurationError("NATIVE_DURATION_PROBE_INVALID")
    return value


def _duration(probe: dict[str, Any], kind: str) -> float:
    streams = [row for row in probe.get("streams", []) if row.get("codec_type") == kind]
    if len(streams) != 1:
        raise NativeDurationError("NATIVE_DURATION_STREAM_MISSING_OR_AMBIGUOUS:" + kind)
    return _finite(streams[0].get("duration", (probe.get("format") or {}).get("duration")), kind)


def _audio_seconds(path: Path) -> float:
    return _duration(_probe(path), "audio")


def _master_native_audio(source: Path, target: Path, speed_factor: float) -> None:
    if not math.isclose(_finite(speed_factor, "speed_factor"), 1.0, abs_tol=1e-9):
        raise NativeDurationError("NATIVE_DURATION_TIME_SCALING_FORBIDDEN")
    before = _audio_seconds(source)
    result = subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(source),
        "-af", _NATIVE_FILTERS, "-codec:a", "libmp3lame", "-b:a", "192k", str(target)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, check=False)
    if result.returncode or not target.is_file() or target.stat().st_size < 2048:
        raise NativeDurationError("NATIVE_DURATION_MASTERING_FAILED")
    if abs(_audio_seconds(target) - before) > MAX_MASTERING_DRIFT_SECONDS:
        raise NativeDurationError("NATIVE_DURATION_MASTERING_CHANGED_TIMING")


@contextmanager
def _native_router_scope(router: Any, plan: dict[str, Any], job_dir: Path, *, worker_seconds=NATIVE_WORKER_SECONDS):
    """Scoped to a verified full take; the ordinary/segment paths are restored."""
    v24, v27 = router.v24, router.v27
    originals = (v24._desired_voice_duration, v24._normalize_chatterbox_audio, v27._natural_voice_target)
    env = {"TAYVORIQ_AUDIO_END_PADDING_SECONDS": "0", "TAYVORIQ_TTS_PROVIDER": "chatterbox",
           "TAYVORIQ_CHATTERBOX_REQUIRED": "true", "TAYVORIQ_CHATTERBOX_ENABLED": "true",
           "TAYVORIQ_FORCE_VOICE_REGENERATION": "true", "TAYVORIQ_EMERGENCY_EDGE_REVIEW": "false",
           "TAYVORIQ_CHATTERBOX_TIMEOUT_SECONDS": str(worker_seconds),
           "TAYVORIQ_NARRATOR_PITCH_FACTOR": "1.0", "TAYVORIQ_CHATTERBOX_MIN_ATEMPO": "1.0",
           "TAYVORIQ_CHATTERBOX_MAX_ATEMPO": "1.0", "TAYVORIQ_NATURAL_VOICE_WPM": str(plan["estimated_wpm"])}
    previous = {key: os.environ.get(key) for key in env}
    captures: list[dict[str, Any]] = []
    raw_path, voice_path = job_dir / "voice_chatterbox_raw.wav", job_dir / "voice.mp3"

    def expected_target(target):
        if _finite(target, "target") != plan["target_duration_seconds"]:
            raise NativeDurationError("NATIVE_DURATION_ROUTER_TARGET_MISMATCH")

    def natural_target(_script, target):
        expected_target(target)
        return plan["target_duration_seconds"]

    def desired(target):
        expected_target(target)
        duration = _audio_seconds(raw_path)
        enforce_native_duration(plan, duration, stage="raw_voice")
        return duration

    def normalize(source, target, factor):
        if Path(source).resolve() != raw_path.resolve() or Path(target).resolve() != voice_path.resolve():
            raise NativeDurationError("NATIVE_DURATION_ROUTER_MEDIA_MISMATCH")
        _master_native_audio(Path(source), Path(target), factor)
        captures.append({"raw_voice_sha256": _file_sha(raw_path),
                         "raw_duration_seconds": _audio_seconds(raw_path),
                         "speed_factor": 1.0, "pitch_factor": 1.0,
                         "mastering_filters": _NATIVE_FILTERS})

    try:
        os.environ.update(env)
        v24._desired_voice_duration, v24._normalize_chatterbox_audio = desired, normalize
        v27._natural_voice_target = natural_target
        yield captures
    finally:
        v24._desired_voice_duration, v24._normalize_chatterbox_audio, v27._natural_voice_target = originals
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _validated_synthesizer(router: Any, *, maximum_takes=NATIVE_MAXIMUM_TAKES):
    import tayvoriq_dual_platform_render_v7 as entry
    return entry._validated_voice_wrapper(router.synthesize_voice, maximum_takes=maximum_takes)


def _assert_native_voice_contract(audio: dict[str, Any], *, package=None, native_delivery=None) -> None:
    import tayvoriq_human_voice_contract_v1 as human_voice
    transcript = audio.get("pre_render_transcript_validation") or {}
    if (transcript.get("passed") is not True
            or _finite(transcript.get("similarity"), "transcript_similarity") < 0.95
            or audio.get("quality_gates_weakened") is not False
            or human_voice.validate_human_voice(audio, transcript, package=package, native_delivery=native_delivery)):
        raise NativeDurationError("NATIVE_EDITORIAL_GOLDEN_VOICE_CONTRACT_FAILED")
    if native_delivery is not None:
        from tayvoriq_calibrated_editorial_compiler_v1 import evaluate_calibrated_spoken_claims
        if evaluate_calibrated_spoken_claims(package, transcript.get("transcript") or "").get("passed") is not True:
            raise NativeDurationError("CALIBRATED_NATIVE_SPOKEN_SCOPE_OR_CTA_MISSING")


def synthesize_native_editorial_voice(package: dict[str, Any], job_dir: Path,
                                      router: Any = None, *, cpu_budget: NativeCpuBudget | None = None,
                                      native_delivery=None) -> dict[str, Any]:
    plan, spoken = _verified_package(package, native_delivery=native_delivery)
    budget = cpu_budget or NativeCpuBudget(native_delivery=native_delivery)
    if budget.delivery_content_sha256 != (_sha(native_delivery) if native_delivery is not None else None):
        raise NativeDurationError("NATIVE_CPU_DELIVERY_BUDGET_MISMATCH")
    expected_budget = (NATIVE_WORKER_SECONDS, NATIVE_MAXIMUM_TAKES)
    if native_delivery is not None:
        from tayvoriq_calibrated_native_delivery_v1 import RUNTIME_BUDGET_CONTRACT
        expected_budget = (RUNTIME_BUDGET_CONTRACT["worker_timeout_seconds"], RUNTIME_BUDGET_CONTRACT["maximum_takes"])
    if (budget.worker_seconds, budget.maximum_takes) != expected_budget:
        raise NativeDurationError("NATIVE_CPU_DELIVERY_BUDGET_MISMATCH")
    with budget.voice_phase(package["platform"]) as evidence:
        audio = _synthesize_verified_native_voice(package, job_dir, plan, spoken, router,
            native_delivery=native_delivery, worker_seconds=budget.worker_seconds, maximum_takes=budget.maximum_takes)
    audio["native_editorial_cpu_budget"] = evidence
    return audio


def _synthesize_verified_native_voice(package, job_dir, plan, spoken, router, *, native_delivery=None,
                                     worker_seconds=NATIVE_WORKER_SECONDS, maximum_takes=NATIVE_MAXIMUM_TAKES):
    if router is None:
        import tayvoriq_tts_router_v28 as router
    job_dir = Path(job_dir).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    raw_path, voice_path = job_dir / "voice_chatterbox_raw.wav", job_dir / "voice.mp3"
    if raw_path.exists() or voice_path.exists():
        raise NativeDurationError("NATIVE_EDITORIAL_FRESH_VOICE_DIRECTORY_REQUIRED")
    from tayvoriq_spoken_claim_contract_v1 import evaluate_spoken_claims, spoken_text
    if native_delivery is not None:
        from tayvoriq_calibrated_editorial_compiler_v1 import evaluate_calibrated_spoken_claims
        evaluate_spoken_claims = evaluate_calibrated_spoken_claims
    routed = _clean(router._spoken_contract_metadata(spoken).get("spoken_contract_text"))
    if not routed or evaluate_spoken_claims(package, text=routed).get("passed") is not True:
        raise NativeDurationError("NATIVE_EDITORIAL_PRONUNCIATION_CHANGED_REQUIRED_CLAIM")
    # Import the legacy validation wrapper before installing scoped overrides;
    # its renderer imports may otherwise rebind the router while a take runs.
    synthesize = _validated_synthesizer(router, maximum_takes=maximum_takes)
    if native_delivery is not None:
        from tayvoriq_native_profile_runtime_v1 import native_profile_scope
        profile_scope = native_profile_scope(native_delivery, package)
    else:
        profile_scope = nullcontext()
    with profile_scope, _native_router_scope(router, plan, job_dir, worker_seconds=worker_seconds) as captures:
        audio = synthesize(spoken, plan["target_duration_seconds"], job_dir)
    if not captures or Path(job_dir / str(audio.get("voice_path") or "")).resolve() != voice_path:
        raise NativeDurationError("NATIVE_EDITORIAL_VOICE_PATH_UNPROVEN")
    if _clean(audio.get("spoken_contract_text")) != routed:
        raise NativeDurationError("NATIVE_EDITORIAL_SPOKEN_TEXT_CHANGED")
    _assert_native_voice_contract(audio, package=package, native_delivery=native_delivery)
    raw_seconds, voice_seconds = _audio_seconds(raw_path), _audio_seconds(voice_path)
    enforce_native_duration(plan, raw_seconds, stage="raw_voice")
    voice_evidence = enforce_native_duration(plan, voice_seconds, stage="mastered_voice")
    if (abs(voice_seconds - raw_seconds) > MAX_MASTERING_DRIFT_SECONDS
            or captures[-1]["raw_voice_sha256"] != _file_sha(raw_path)):
        raise NativeDurationError("NATIVE_EDITORIAL_VOICE_TIMING_OR_HASH_CHANGED")
    audio["voice_duration_seconds"] = voice_seconds
    audio["raw_voice_duration_seconds"] = raw_seconds
    audio["target_voice_duration_seconds"] = plan["target_duration_seconds"]
    audio["duration_delta_seconds"] = voice_seconds - plan["target_duration_seconds"]
    audio["tts_text"] = routed
    number_tokens = re.findall(r"(?<![\w])(?:\d{1,3}(?:\.\d{3})+|\d{1,6}(?:,\d+)?)(?![\w])",
                               _clean(package["script"]))
    number_map = {token: spoken_text(token) for token in number_tokens}
    if re.search(r"\d", routed) or any(re.search(r"\d", value) for value in number_map.values()):
        raise NativeDurationError("NATIVE_EDITORIAL_NUMBER_SPEECH_UNPROVEN")
    audio["number_pronunciation_replacements"] = number_map
    audio["spoken_number_normalization_required"] = bool(number_map)
    audio["spoken_number_normalization_passed"] = True
    audio["speech_preflight_version"] = "native-editorial-german-number-verbalization-v1"
    audio["native_editorial_duration"] = {
        **voice_evidence, "schema": SCHEMA, "duration_contract_sha256": _sha(plan),
        "script_sha256": _sha(_clean(package["script"])), "spoken_text_sha256": _sha(spoken),
        "routed_spoken_text_sha256": _sha(routed), "voice_sha256": _file_sha(voice_path),
        "tail_padding_seconds": 0.0, **captures[-1], "quality_gates_weakened": False,
    }
    return audio


def validate_final_duration(package: dict[str, Any], video_path: Path, *,
                            voice_path: Path, native_delivery=None) -> dict[str, Any]:
    plan, _ = _verified_package(package, native_delivery=native_delivery)
    video_path, voice_path = Path(video_path), Path(voice_path)
    voice_seconds = _audio_seconds(voice_path)
    enforce_native_duration(plan, voice_seconds, stage="published_voice")
    probe = _probe(video_path)
    video_seconds, audio_seconds = _duration(probe, "video"), _duration(probe, "audio")
    container_seconds = _finite((probe.get("format") or {}).get("duration"), "container")
    for stage, duration in (("final_video", video_seconds), ("final_audio", audio_seconds),
                            ("final_container", container_seconds)):
        enforce_native_duration(plan, duration, stage=stage)
        if abs(duration - voice_seconds) > MAX_MASTERING_DRIFT_SECONDS:
            raise NativeDurationError("NATIVE_DURATION_FINAL_MEDIA_EXTENDED_OR_TRUNCATED:" + stage)
    return {"schema": SCHEMA, "passed": True, "target_seconds": plan["target_duration_seconds"],
            "voice_seconds": voice_seconds, "video_seconds": video_seconds,
            "audio_seconds": audio_seconds, "container_seconds": container_seconds,
            "video_sha256": _file_sha(video_path), "voice_sha256": _file_sha(voice_path),
            "script_sha256": _sha(_clean(package["script"])), "duration_contract_sha256": _sha(plan),
            "tail_padding_seconds": 0.0, "quality_gates_weakened": False}
