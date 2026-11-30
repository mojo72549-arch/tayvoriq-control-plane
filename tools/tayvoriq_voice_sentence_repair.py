"""Find and replace full sentences while keeping the untouched PCM byte-identical."""
from array import array
from difflib import SequenceMatcher
import io
import math
import re
import sys
import wave

from tayvoriq_native_voice_diagnostic_job import require
from tayvoriq_segmented_voice import surface


def spoken_surface(text):
    return "".join(re.findall(r"\w+", surface(text)))


def pcm(data):
    with wave.open(io.BytesIO(data)) as audio:
        require(audio.getnchannels() == 1 and audio.getsampwidth() == 2 and audio.getframerate() == 24000
                and audio.getcomptype() == "NONE", "VOICE_CANDIDATE_REPAIR_PCM_INVALID")
        return audio.getframerate(), audio.readframes(audio.getnframes())


def quiet_cut(samples, rate, left, right):
    require(-.10 <= right - left <= 1.25, "VOICE_CANDIDATE_REPAIR_BOUNDARY_INVALID")
    low = max(0, round((min(left, right) - .065) * rate))
    high = min(len(samples), round((max(left, right) + .065) * rate))
    middle = (left + right) * rate / 2
    silence = max(2, round(.004 * rate))
    cuts, first = [], None
    for pos in range(low, high + 1):
        if pos < high and abs(samples[pos]) <= 96:
            if first is None:
                first = pos
        elif first is not None:
            if pos - first >= silence:
                cuts.append(min(max(round(middle), first + silence // 2), pos - silence // 2))
            first = None
    require(cuts, "VOICE_CANDIDATE_REPAIR_NO_QUIET_BOUNDARY")
    return min(cuts, key=lambda pos: abs(pos - middle))


def replacement_ranges(raw, source, words):
    rate, frames = pcm(raw)
    duration = len(frames) / (2 * rate)
    sentences = re.split(r"(?<=[.!?])\s+", source.strip())
    parts = [spoken_surface(text) for text in sentences]
    expected = "".join(parts)
    observed = ""
    word_at = []
    for text, first, last in words:
        key = spoken_surface(text)
        require(math.isfinite(first) and math.isfinite(last) and 0 <= first <= last <= duration + .15,
                "VOICE_CANDIDATE_REPAIR_WORD_TIMING_INVALID")
        observed += key
        word_at.extend([(first, last)] * len(key))
    align = SequenceMatcher(None, expected, observed, autojunk=False)
    require(expected and observed and align.ratio() >= .94, "VOICE_CANDIDATE_REPAIR_ALIGNMENT_UNCERTAIN")
    mapping = {}
    mismatches = []
    for kind, a, b, c, _ in align.get_opcodes():
        if kind == "equal":
            mapping.update({i: c + i - a for i in range(a, b)})
        else:
            mismatches.append((a, max(a + 1, b)))
    ranges, start = [], 0
    for text, key in zip(sentences, parts, strict=True):
        end = start + len(key)
        if any(a < end and b > start for a, b in mismatches):
            if ranges and ranges[-1][1] == start:
                ranges[-1] = (ranges[-1][0], end, ranges[-1][2] + " " + text)
            else:
                ranges.append((start, end, text))
        start = end
    require(0 < len(ranges) <= 3 and sum(len(text) for _, _, text in ranges) < len(source) * .65,
            "VOICE_CANDIDATE_REPAIR_SCOPE_UNCERTAIN")
    samples = array("h", frames)
    if sys.byteorder != "little":
        samples.byteswap()
    edits = []
    last_cut = -1
    for start, end, text in ranges:
        if start:
            previous = mapping.get(start - 1)
            require(previous is not None and previous + 1 < len(word_at), "VOICE_CANDIDATE_REPAIR_LEFT_ANCHOR_MISSING")
            a = quiet_cut(samples, rate, word_at[previous][1], word_at[previous + 1][0])
        else:
            a = 0
        if end < len(expected):
            following = mapping.get(end)
            require(following is not None and following > 0, "VOICE_CANDIDATE_REPAIR_RIGHT_ANCHOR_MISSING")
            b = quiet_cut(samples, rate, word_at[following - 1][1], word_at[following][0])
        else:
            b = len(samples)
        require(last_cut < a < b and b - a >= rate // 4, "VOICE_CANDIDATE_REPAIR_CUT_OVERLAP")
        edits.append(dict(start_frame=a, end_frame=b, text=text))
        last_cut = b
    return edits


def splice(raw, edits, clips):
    rate, source = pcm(raw)
    out = io.BytesIO()
    previous = 0
    with wave.open(out, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for edit, clip in zip(edits, clips, strict=True):
            a, b = edit["start_frame"], edit["end_frame"]
            _, replacement = pcm(clip)
            require(0 <= previous <= a < b <= len(source) // 2 and len(replacement) >= rate,
                    "VOICE_CANDIDATE_REPAIR_CLIP_INVALID")
            audio.writeframesraw(source[2 * previous:2 * a])
            audio.writeframesraw(replacement)
            previous = b
        audio.writeframesraw(source[2 * previous:])
    return out.getvalue()
