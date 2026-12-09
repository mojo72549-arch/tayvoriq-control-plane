import os, json, time, hashlib, re
from pathlib import Path
import torch, torchaudio
from chatterbox.mtl_tts import ChatterboxMultilingualTTS
import chatterbox.mtl_tts as mtl
import gc
from huggingface_hub import hf_hub_download

ROOT=Path(os.environ.get('TAYVORIQ_PRODUCTION_WORKDIR',Path(__file__).parent)).resolve()
os.environ['HF_HUB_DISABLE_XET']='1'
torch.set_num_threads(min(4,os.cpu_count() or 2))
print('Loading local CPU narration model',flush=True)
checkpoint=Path(hf_hub_download(repo_id='ResembleAI/chatterbox',filename='ve.pt',local_files_only=True)).parent
print('Load voice encoder',flush=True)
ve=mtl.VoiceEncoder()
ve.load_state_dict(torch.load(checkpoint/'ve.pt',map_location='cpu',weights_only=True,mmap=True),assign=True)
ve.eval()
print('Load narration text model',flush=True)
t3=mtl.T3(mtl.T3Config.multilingual())
state=mtl.load_safetensors(checkpoint/'t3_mtl23ls_v2.safetensors')
t3.load_state_dict(state,assign=True);del state;gc.collect()
t3.eval()
print('Use memory-mapped original precision for narrator fidelity',flush=True)
gc.collect()
print('Load audio generator',flush=True)
s3gen=mtl.S3Gen()
s3gen.load_state_dict(torch.load(checkpoint/'s3gen.pt',map_location='cpu',weights_only=True,mmap=True),assign=True)
s3gen.eval()
tokenizer=mtl.MTLTokenizer(str(checkpoint/'grapheme_mtl_merged_expanded_v1.json'))
model=ChatterboxMultilingualTTS(t3,s3gen,ve,tokenizer,'cpu')
model.prepare_conditionals(str(ROOT/'approved-narrator.flac'),exaggeration=0.4)
print('Approved narrator reference loaded',flush=True)
plans=Path(os.environ.get('TAYVORIQ_EPISODE_CONFIG_DIR',ROOT.parent/'everyday-motion/config/story-episodes'))
for episode_id in ['alltag-zweite-brotdose','alltag-fehler-kassenzettel']:
 plan=json.loads((plans/(episode_id+'.json')).read_text())
 out=ROOT/episode_id/'voice-original';out.mkdir(parents=True,exist_ok=True)
 for number,scene in enumerate(plan['scenes']):
  dest=out/(scene['id']+'.wav');meta=dest.with_suffix('.json')
  text=scene['spoken'];digest=hashlib.sha256(text.encode()).hexdigest()
  retry=int(os.environ.get('REPAIR_NARRATION','0'))
  asr=dest.with_suffix('.asr.json')
  if retry and (not asr.exists() or json.loads(asr.read_text()).get('pass')):continue
  if not retry and dest.exists() and meta.exists() and json.loads(meta.read_text()).get('text_sha256')==digest:
   print('Checkpoint',episode_id,scene['id'],flush=True);continue
  chunks=[];current=''
  for sentence in re.split(r'(?<=[.!?])\s+',text):
   if (retry or len(current)+len(sentence)>130) and current: chunks.append(current);current=''
   current=(current+' '+sentence).strip()
  if current: chunks.append(current)
  waves=[];started=time.time()
  for index,chunk in enumerate(chunks):
   torch.manual_seed(20261209+number*17+index+811*retry)
   print('Generate',episode_id,scene['id'],index+1,len(chunks),flush=True)
   wave=model.generate(chunk,language_id='de',exaggeration=0.4,cfg_weight=0.45,
                       temperature=0.8,repetition_penalty=2.0)
   waves.append(wave.cpu())
   if index+1<len(chunks): waves.append(torch.zeros((1,round(model.sr*0.18))))
  wav=torch.cat(waves,dim=1)
  torchaudio.save(str(dest),wav,model.sr)
  record={'scene_id':scene['id'],'text':text,'text_sha256':digest,
          'duration':wav.shape[1]/model.sr,'sample_rate':model.sr,
          'provider':'Chatterbox local CPU','reference':'approved-narrator.flac',
          'elapsed':round(time.time()-started,2),'additional_cost_eur':0}
  meta.write_text(json.dumps(record,ensure_ascii=False,indent=2))
  print('SAVED',episode_id,scene['id'],record['duration'],record['elapsed'],flush=True)
print('NARRATION_GENERATED',flush=True)
