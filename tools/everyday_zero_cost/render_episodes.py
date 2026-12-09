import os
import json,subprocess,math,re,hashlib,wave,textwrap
from pathlib import Path
from difflib import SequenceMatcher
import numpy as np
import soundfile as sf
ROOT=Path(os.environ.get('TAYVORIQ_PRODUCTION_WORKDIR',Path(__file__).parent)).resolve()
MEDIA=ROOT/'media';PLANS=Path(os.environ.get('TAYVORIQ_EPISODE_CONFIG_DIR',ROOT.parent/'everyday-motion/config/story-episodes'))
# Each cut is source id, in-point, horizontal focus, zoom, vertical focus.
CUTS={
'alltag-zweite-brotdose':{
'hook':[(8616852,0,.25,1,0),(4992095,1,.48,1,0),(8616852,8,.25,1,0)],
'routine':[(8616951,1,.75,1,0),(4992095,5,.45,1.15,.5)],
'discovery':[(8616852,12,.25,1,0),(8616858,0,.55,1,0),(8616852,18,.25,1,0)],
'sharing':[(8616863,1,.56,1,0),(8616858,3,.5,1,0),(8616863,10,.56,1,0)],
'question':[(4992095,0,.5,1.15,.6),(8616852,5,.25,1,0)],
'answer':[(8616863,16,.56,1,0),(8616858,0,.6,1.08,.7),(8616852,14,.25,1,0)],
'ending':[(4992095,6,.47,1,0),(7876835,7,.82,1,0),(8616951,14,.54,1,0)]},
'alltag-fehler-kassenzettel':{
'hook':[(5103988,0,.60,1.55,1),(28827282,0,.5,1.3,1),(5103997,0,.6,2.2,1)],
'error':[(5103989,2,.25,2.0,1),(28827282,2,.54,1.35,1)],
'pressure':[(5103988,7,.60,1.55,1),(5103989,7,.25,2.0,1)],
'decision':[(28827282,0,.54,1.35,1),(5103988,8,.66,1.9,1),(5103989,1,.25,2.0,1)],
'repair':[(5103997,3,.6,2.2,1),(5103988,11,.6,2.2,1)],
'question':[(8576643,0,.46,1,0),(8576694,0,.44,1,0)],
'ending':[(8576686,0,.48,1,0),(8576643,4,.5,1,0)]}}
def run(args):
 r=subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
 if r.returncode:raise RuntimeError(r.stderr.decode(errors='replace')[-2500:])
def probe(path):return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)]))
def stamp(sec):
 c=round(sec*100);return f'{c//360000}:{c//6000%60:02}:{c//100%60:02}.{c%100:02}'
def subtitle_events(text,asr,offset):
 expected=text.split();heard=asr['words'];norm=lambda t:re.sub(r'[^\wäöüß]','',t.lower())
 a=[norm(w) for w in expected];b=[norm(w['word']) for w in heard];times={}
 for i,j,n in SequenceMatcher(None,a,b).get_matching_blocks():
  for k in range(n):times[i+k]=(heard[j+k]['start'],heard[j+k]['end'])
 for i in range(len(expected)):
  if i not in times:
   prev=times.get(i-1,(0,0))[1];nxt=next((times[j][0] for j in range(i+1,len(expected)) if j in times),prev+.3);times[i]=(prev,max(prev+.12,nxt))
 groups=[];group=[]
 for i,w in enumerate(expected):
  if group and (len(' '.join(expected[j] for j in group))+len(w)>53 or times[i][1]-times[group[0]][0]>3.3):groups.append(group);group=[]
  group.append(i)
  if w.endswith(('.', '?', '!')):groups.append(group);group=[]
 if group:groups.append(group)
 events=[]
 for ids in groups:
  words=' '.join(expected[i] for i in ids);lines=textwrap.wrap(words,29,break_long_words=False,break_on_hyphens=False)
  if len(lines)>2:lines=[' '.join(expected[i] for i in ids[:len(ids)//2]),' '.join(expected[i] for i in ids[len(ids)//2:])]
  events.append((offset+times[ids[0]][0],offset+times[ids[-1]][1]+.10,'\\N'.join(lines)))
 return events

def music(path,duration):
 sr=24000;t=np.arange(round(duration*sr))/sr;out=np.zeros(len(t));chords=[[146.832,184.997,220],[123.471,146.832,184.997],[97.999,123.471,146.832],[110,138.591,164.814]]
 for n,start in enumerate(np.arange(0,duration,4)):
  for j,f in enumerate(chords[n%4]):
   dt=t-start-j*.38;env=np.where(dt>=0,np.exp(-np.maximum(dt,0)/2.4)*(1-np.exp(-np.maximum(dt,0)*12)),0)
   out+=(np.sin(2*np.pi*f*t)+.18*np.sin(2*np.pi*2*f*t))*env*.018
 out*=np.minimum(t/1,1)*np.minimum(np.maximum(duration-t,0)/2,1)
 with wave.open(str(path),'wb') as f:f.setnchannels(1);f.setsampwidth(2);f.setframerate(sr);f.writeframes((np.clip(out,-1,1)*32767).astype('<i2').tobytes())

for episode_id,scenes in CUTS.items():
 plan=json.loads((PLANS/(episode_id+'.json')).read_text());folder=ROOT/episode_id;voice=folder/'voice-original';cutsdir=folder/'cuts';cutsdir.mkdir(exist_ok=True)
 if not all((voice/(s['id']+'.asr.json')).exists() and json.loads((voice/(s['id']+'.asr.json')).read_text())['pass'] for s in plan['scenes']):
  print('WAIT_FOR_QA',episode_id,flush=True);continue
 if (folder/'render.json').exists():continue
 audio=[];timeline=[];captions=[(0,1.5,'Fiktive Geschichte\\Nmit Symbolaufnahmen')];offset=1.5;shotnum=0
 # Disclosure has its own opening shot and no competing subtitle text.
 allscenes=[{'id':'disclosure','spoken':''}]+plan['scenes']
 for scene in allscenes:
  sid=scene['id']
  if sid=='disclosure':duration=1.5;choices=[scenes['hook'][0]];sceneoff=0
  else:
   m=json.loads((voice/(sid+'.json')).read_text());assert m['text']==scene['spoken'],'Stale narration text';asr=json.loads((voice/(sid+'.asr.json')).read_text())
   if not asr['pass']:raise RuntimeError('Narration requires repair: '+episode_id+'/'+sid)
   duration=m['duration']+.25;sceneoff=offset;captions+=subtitle_events(scene['spoken'],asr,offset);audio.append(voice/(sid+'.wav'));offset+=duration;choices=scenes[sid]
  slice_duration=duration/len(choices)
  for index,(source,start,focus,zoom,vertical) in enumerate(choices):
   src=MEDIA/(str(source)+'.mp4');info=probe(src);st=info['streams'][0];w,h=st['width'],st['height'];available=float(info['format']['duration'])
   ch=int(h/zoom)//2*2;cw=int(ch*9/16)//2*2;cx=int((w-cw)*focus)//2*2;cy=int((h-ch)*vertical)//2*2
   length=min(slice_duration,available-start-.04);speed=length/slice_duration
   if speed<.6: start=max(0,available-slice_duration-.1);length=min(slice_duration,available-start-.04);speed=length/slice_duration
   dest=cutsdir/f'{shotnum:03}.mp4';shotnum+=1
   filt=f'trim=duration={length},setpts=(PTS-STARTPTS)/{speed},crop={cw}:{ch}:{cx}:{cy},scale=1080:1920:flags=lanczos,fps=25,setsar=1,eq=saturation=0.93:contrast=1.025:brightness=-0.006'
   if sid=='disclosure':filt+=',fade=t=in:st=0:d=0.25'
   if sid=='ending' and index==len(choices)-1:filt+=f',fade=t=out:st={max(0,slice_duration-.5)}:d=0.5'
   if not dest.exists():run(['ffmpeg','-y','-threads','2','-ss',str(start),'-i',str(src),'-vf',filt,'-t',str(slice_duration),'-an','-c:v','libx264','-preset','fast','-crf','20','-threads','2','-pix_fmt','yuv420p',str(dest)])
   timeline.append({'scene':sid,'source_id':source,'in':start,'duration':slice_duration,'crop':[cw,ch,cx,cy],'speed':speed,'output':dest.name})
  print('CUT',episode_id,sid,round(duration,2),flush=True)
 (folder/'timeline.json').write_text(json.dumps(timeline,indent=2));concat=folder/'cuts.txt';concat.write_text(''.join(f"file '{p.resolve()}'\n" for p in sorted(cutsdir.glob('*.mp4'))))
 run(['ffmpeg','-y','-f','concat','-safe','0','-i',str(concat),'-c','copy',str(folder/'picture.mp4')])
 sr=24000;samples=[np.zeros(round(1.5*sr),dtype=np.int16)]
 for p in audio:
  samples.append((np.clip(sf.read(p,dtype='float32')[0],-1,1)*32767).astype('<i2'))
  samples.append(np.zeros(round(.25*sr),dtype=np.int16))
 with wave.open(str(folder/'narration.wav'),'wb') as f:f.setnchannels(1);f.setsampwidth(2);f.setframerate(sr);f.writeframes(np.concatenate(samples).tobytes())
 ass='[Script Info]\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,DejaVu Sans,56,&H00FFFFFF,&H00FFFFFF,&H00181818,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,100,100,250,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
 ass+=''.join(f'Dialogue: 0,{stamp(a)},{stamp(min(b,offset))},Default,,0,0,0,,{text}\n' for a,b,text in captions);(folder/'captions.ass').write_text(ass)
 music(folder/'music.wav',offset)
 master=folder/('TAYVORIQ_'+('Die_zweite_Brotdose' if episode_id.endswith('brotdose') else 'Der_Fehler_auf_dem_Kassenzettel')+'_9x16_DE.mp4')
 run(['ffmpeg','-y','-i',str(folder/'picture.mp4'),'-i',str(folder/'narration.wav'),'-i',str(folder/'music.wav'),'-filter_complex',f'[0:v]ass={folder}/captions.ass[v];[1:a]highpass=f=65,loudnorm=I=-16.6:TP=-1.5:LRA=9[a];[2:a]loudnorm=I=-30.5:TP=-3:LRA=7[m];[a][m]amix=inputs=2:normalize=0,alimiter=limit=0.80:level=false[out]','-map','[v]','-map','[out]','-c:v','libx264','-preset','fast','-crf','20','-threads','2','-c:a','aac','-b:a','160k','-ar','48000','-movflags','+faststart','-t',str(offset),str(master)])
 preview=folder/'preview.mp4';run(['ffmpeg','-y','-i',str(master),'-vf','scale=540:960','-c:v','libx264','-preset','fast','-crf','26','-maxrate','800k','-bufsize','1600k','-threads','2','-c:a','aac','-b:a','64k','-movflags','+faststart',str(preview)])
 info=probe(master);result={'episode_id':episode_id,'master':str(master),'preview':str(preview),'duration':float(info['format']['duration']),'resolution':[1080,1920],'sha256':hashlib.sha256(master.read_bytes()).hexdigest(),'additional_cost_eur':0,'state':'EDITORIAL_REVIEW_REQUIRED','automatic_publish':False,'fiction':True,'symbolic_footage':True,'limitations':['Nicht alle konkreten Handlungen des Sprechertexts sind im kostenlosen Material sichtbar.','Keine durchgehend gespielte Filmszene; Erzählerfassung mit Symbolaufnahmen.']}
 (folder/'render.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print('RENDERED',result,flush=True)
