import os
import json,time,subprocess,sys
from pathlib import Path
ROOT=Path(os.environ.get('TAYVORIQ_PRODUCTION_WORKDIR',Path(__file__).parent)).resolve()
while 'NARRATION_GENERATED' not in (ROOT/'narration-original.log').read_text(errors='replace'):
 time.sleep(3)
SCRIPTS=Path(__file__).parent
print('Narration complete; checking remaining scenes',flush=True)
for attempt in range(3):
 subprocess.run([sys.executable,'-u',str(SCRIPTS/'check_narration.py')],check=True)
 bad=[str(p) for p in ROOT.glob('alltag-*/voice-original/*.asr.json') if not json.loads(p.read_text())['pass']]
 print('REPAIR_REQUIRED',bad,flush=True)
 if not bad:break
 if attempt==2:raise RuntimeError('Narration still needs review: '+str(bad))
 import os
 subprocess.run([sys.executable,'-u',str(SCRIPTS/'generate_narration.py')],check=True,env={**os.environ,'REPAIR_NARRATION':str(attempt+1)})
subprocess.run([sys.executable,'-u',str(SCRIPTS/'render_episodes.py')],check=True)
print('BOTH_CUTS_RENDERED',flush=True)
