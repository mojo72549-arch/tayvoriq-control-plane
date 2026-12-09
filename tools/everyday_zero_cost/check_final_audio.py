import json,subprocess,re
from pathlib import Path
from difflib import SequenceMatcher
import numpy as np
from faster_whisper import WhisperModel
ROOT=Path(__file__).parent
model=WhisperModel('small',device='cpu',compute_type='int8',cpu_threads=4)
def tokens(s):return re.findall(r'[\wäöüß]+',s.lower().replace('dabeihat','dabei hat').replace('zurückwollte','zurück wollte').replace('kleinmachen','klein machen'))
for meta in ROOT.glob('alltag-*/render.json'):
 j=json.loads(meta.read_text());dest=meta.with_name('final-audio-review.json')
 if dest.exists() and json.loads(dest.read_text()).get('master_sha256')==j['sha256']:continue
 raw=subprocess.check_output(['ffmpeg','-v','error','-i',j['master'],'-f','f32le','-ac','1','-ar','16000','-'])
 audio=np.frombuffer(raw,dtype='<f4');parts,info=model.transcribe(audio,language='de',initial_prompt='Leo, Ben, Daniel, Jonas, Nora, Mila. Brotdose. Kassenzettel.',beam_size=5)
 transcript=' '.join(s.text.strip() for s in parts)
 plan=json.loads((ROOT.parent/'everyday-motion/config/story-episodes'/(j['episode_id']+'.json')).read_text());expected=' '.join(s['spoken'] for s in plan['scenes'])
 a,b=tokens(expected),tokens(transcript);ops=SequenceMatcher(None,a,b).get_opcodes();errors=sum(max(i2-i1,j2-j1) for tag,i1,i2,j1,j2 in ops if tag!='equal')
 result={'master_sha256':j['sha256'],'expected':expected,'transcript':transcript,'error_ratio':round(errors/len(a),3),'pass':errors/len(a)<.16,'source':'Decoded final MP4 after mixing'}
 dest.write_text(json.dumps(result,ensure_ascii=False,indent=2));print(j['episode_id'],json.dumps(result,ensure_ascii=False),flush=True)
