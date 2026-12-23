#!/usr/bin/env python3
"""Job-local FFmpeg adapter for the native YouTube narration mux, before visual review."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def configure(env, root):
    original = shutil.which(env.get('FFMPEG_EXE') or env.get('FFMPEG_PATH') or 'ffmpeg')
    if not original:
        return
    adapter = root/'youtube-mux'
    shutil.copyfile(__file__,adapter)
    adapter.chmod(0o700)
    env.update(FFMPEG_EXE=str(adapter), TAYVORIQ_CUE_FFMPEG=str(Path(original).absolute()))


def timestamp(seconds):
    m,cs = divmod(round(seconds*100),6000)
    return f'0:{m:02}:{cs//100:02}.{cs%100:02}'


def cue(end):
    """Small, non-interactive label above the centre, clear of native captions and controls."""
    data = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Note,DejaVu Sans,55,&H00FFFFFF,&H00FFFFFF,&H40150907,&H80150907,-1,0,0,0,100,100,0,0,1,3,1,5,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    # Motion completes in 220 ms. A turquoise point crosses the small orbital arc.
    for motion, content in (
        ('557,461,557,445,0,220', 'Abonnieren'),
        ('373,464,373,448,0,220', r'{\p1\bord1\shad0\1c&HECDF75&}m 0 23 b 4 5 41 -6 46 3 b 53 16 1 36 0 23 m 3 22 b 5 29 48 13 43 4 b 39 0 6 11 3 22'),
        ('353,461,387,441,0,760', r'{\p1\bord1\shad0}m 0 5 b 0 -2 10 -2 10 5 b 10 12 0 12 0 5'),
    ):
        tag = r'{\an5\move('+motion+r')\fad(180,240)}'
        data += f'Dialogue: 0,{timestamp(end-1.85)},{timestamp(end)},Note,,0,0,0,,{tag}{content}\n'
    return data


def matches(args, root):
    # All other uses, including TikTok, inspections and audio preparation, pass through unchanged.
    if len(args) < 14 or args[:2] != ['-y','-i'] or '-filter_complex' not in args or '-t' not in args:
        return False
    output = Path(args[-1]).resolve()
    return (output.is_relative_to(root/'media') and output.parts[-2:] == ('youtube_shorts','short.mp4')
            and Path(args[2]).resolve() == output.with_name('short_silent.mp4')
            and '-c:v' in args and args[args.index('-c:v')+1:][:1] == ['copy'])


def mux(args, root, ffmpeg):
    if not matches(args,root):
        return False
    pad = re.fullmatch(r'\[1:a\]apad=pad_dur=([0-9.]+)\[a\]',args[args.index('-filter_complex')+1])
    if not pad:
        return False
    end = float(args[args.index('-t')+1])-float(pad[1])
    if not 24 <= end <= 45:
        return False
    out = Path(args[-1])
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        asset = Path(tmp)/'hint.ass'
        asset.write_text(cue(end),encoding='utf-8')
        i = args.index('-c:v')
        opts = ['-vf',f'ass={asset}','-c:v','libx264','-preset','veryfast','-threads','2',
                '-crf','17','-maxrate','6200k','-bufsize','12000k','-pix_fmt','yuv420p']
        run = subprocess.run([ffmpeg,*args[:i],*opts,*args[i+2:]],check=False)
        if run.returncode:
            return False
    out.with_suffix('.cue-sha256').write_text(sha256(out.read_bytes()).hexdigest())
    return True


def verified_variant(job, brief, text):
    plan = brief['source_context']['platform_production']
    if not text['script'].strip().endswith(brief['retention']['cta_text']):
        return None
    if plan['planned_variant'] == 'A':
        return 'A'
    proof = job/'youtube_shorts/short.cue-sha256'
    if proof.is_file() and proof.read_text() == sha256((job/'short_youtube.mp4').read_bytes()).hexdigest():
        return 'B'
    return None


if __name__ == '__main__':
    ffmpeg = os.environ['TAYVORIQ_CUE_FFMPEG']
    args = sys.argv[1:]
    if not mux(args, Path(__file__).resolve().parent, ffmpeg):
        os.execv(ffmpeg,[ffmpeg,*args])
