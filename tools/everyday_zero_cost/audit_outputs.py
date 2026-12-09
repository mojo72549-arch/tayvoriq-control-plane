import json,subprocess,re,hashlib
from pathlib import Path
ROOT=Path(__file__).parent
for folder in ROOT.glob('alltag-*'):
 meta=folder/'render.json'
 if not meta.exists():continue
 j=json.loads(meta.read_text());master=Path(j['master'])
 p=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(master)]))
 v=next(s for s in p['streams'] if s['codec_type']=='video');a=next(s for s in p['streams'] if s['codec_type']=='audio')
 duration=float(p['format']['duration']);checks={'portrait_1080x1920':(v['width'],v['height'])==(1080,1920),'h264':v['codec_name']=='h264','audio_aac':a['codec_name']=='aac','duration_55_to_100_seconds':55<duration<100,'audio_video_sync':abs(float(v['duration'])-float(a['duration']))<.12,'file_hash_matches':hashlib.sha256(master.read_bytes()).hexdigest()==j['sha256']}
 r=subprocess.run(['ffmpeg','-hide_banner','-i',str(master),'-af','loudnorm=I=-16:TP=-1:LRA=9:print_format=json','-vn','-f','null','-'],capture_output=True,check=True)
 text=r.stderr.decode();metrics=json.loads(re.search(r'\{[^{}]+"input_i"[^{}]+\}',text).group());checks['peak_below_minus_one']=float(metrics['input_tp'])<=-1;checks['integrated_loudness_suitable']=-18<=float(metrics['input_i'])<=-14
 asr=[json.loads(f.read_text()) for f in (folder/'voice-original').glob('*.asr.json')];checks['all_7_scene_transcripts_checked']=len(asr)==7 and all(x['pass'] for x in asr)
 caps=(folder/'captions.ass').read_text();checks['at_most_two_caption_lines']=all(line.count('\\N')<=1 for line in caps.splitlines() if line.startswith('Dialogue:'))
 result={'technical_checks':checks,'technical_pass':all(checks.values()),'audio_metrics':metrics,'speech_qa_error_ratios':[x['error_ratio'] for x in asr],'editorial_state':'HUMAN_REVIEW_REQUIRED','fiction':True,'additional_cost_eur':0,'limitations':j['limitations']}
 (folder/'quality-review.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(folder.name,json.dumps(result,ensure_ascii=False),flush=True)
