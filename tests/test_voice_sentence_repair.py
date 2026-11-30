import io
from pathlib import Path
import sys
import wave

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_voice_sentence_repair import pcm, replacement_ranges, splice


def wav(frames):
    result = io.BytesIO()
    with wave.open(result, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(frames)
    return result.getvalue()


def test_edit_covers_only_the_failed_sentence_between_unchanged_anchors():
    source = "Die vollständig gespeicherte Zahlenreihe bleibt gültig. Die Stadt ändert den Mietspiegel. Danach folgen Hinweise und die Berechnung."
    observed = source.replace("Mietspiegel", "Mietspiel").split()
    words = [(text, i * .25, (i + 1) * .25 - .04) for i, text in enumerate(observed)]
    raw = wav(b"\0\0" * 24000 * 6)
    edits = replacement_ranges(raw, source, words)
    assert len(edits) == 1
    assert edits[0]["text"] == "Die Stadt ändert den Mietspiegel."
    assert edits[0]["start_frame"] > 0 and edits[0]["end_frame"] < 24000 * 6
    clip = wav(b"\x10\x40" * 24000)
    final = pcm(splice(raw, edits, [clip]))[1]
    a,b = (edits[0][k] * 2 for k in ("start_frame", "end_frame"))
    original = pcm(raw)[1]
    assert final == original[:a] + pcm(clip)[1] + original[b:]
    with pytest.raises(ValueError,match="NO_QUIET_BOUNDARY"):
        replacement_ranges(wav(b"\x10\x40" * 24000 * 6), source, words)
