import os
import json,re,hashlib,time
import soundfile as sf
from scipy.signal import resample_poly
from pathlib import Path
from difflib import SequenceMatcher
from faster_whisper import WhisperModel
ROOT=Path(os.environ.get('TAYVORIQ_PRODUCTION_WORKDIR',Path(__file__).parent)).resolve()
model=WhisperModel('small',device='cpu',compute_type='int8',cpu_threads=4)
def tokens(s):return re.findall(r'[\wäöüß]+',s.lower().replace('dabeihat','dabei hat').replace('zurückwollte','zurück wollte').replace('kleinmachen','klein machen'))
report=[]
for folder in sorted(ROOT.glob('alltag-*/voice-original')):
 for meta in sorted(folder.glob('*.json')):
  if meta.name.endswith('.asr.json'):continue
  m=json.loads(meta.read_text());wav=meta.with_suffix('.wav');dest=meta.with_suffix('.asr.json')
  digest=hashlib.sha256(wav.read_bytes()).hexdigest()
  if dest.exists() and json.loads(dest.read_text()).get('audio_sha256')==digest and json.loads(dest.read_text()).get('qa_version')==3:continue
  audio,sr=sf.read(wav,dtype='float32');audio=resample_poly(audio,2,3) if sr==24000 else audio
  segments,info=model.transcribe(audio,language='de',initial_prompt='Leo, Ben, Daniel, Jonas, Nora, Mila. Brotdose. Kassenzettel.',beam_size=5,word_timestamps=True,vad_filter=False)
  parts=list(segments);heard=' '.join(s.text.strip() for s in parts)
  a,b=tokens(m['text']),tokens(heard);ops=SequenceMatcher(None,a,b).get_opcodes()
  errors=sum(max(i2-i1,j2-j1) for tag,i1,i2,j1,j2 in ops if tag!='equal')
  missing=max([i2-i1 for tag,i1,i2,j1,j2 in ops if tag in ('delete','replace')]+[0])
  words=[{'word':w.word.strip(),'start':w.start,'end':w.end,'probability':w.probability} for s in parts for w in s.words or []]
  result={'qa_version':3,'audio_sha256':digest,'expected':m['text'],'transcript':heard,'error_ratio':round(errors/max(1,len(a)),3),'max_unmatched_run':missing,'words':words,'pass':errors/max(1,len(a))<=.16 and missing<=3,'language_probability':info.language_probability}
  dest.write_text(json.dumps(result,ensure_ascii=False,indent=2));print(folder.parent.name,meta.stem,result['pass'],result['error_ratio'],heard,flush=True)
  report.append(result)
print('ASR_COMPLETE',flush=True)
