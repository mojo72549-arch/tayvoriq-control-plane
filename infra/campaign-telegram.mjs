import {createHash} from 'node:crypto';
import {createControlLink} from './tayvoriq-control-access.js';

const origin='https://tayvoriq-control-center.vercel.app';
const repository='mojo72549-arch/tayvoriq-control-plane';
const input=JSON.parse(process.env.CAMPAIGN_INPUT||'{}');
const version=input.version,clipId=input.clip_id;
const formats=new Map([['scientu-markenspot',['Hochformat',1080,1920]],['scientu-markenspot-quer',['Querformat',1920,1080]],['scientu-markenspot-kurz',['Kurzspot im Hochformat',1080,1920]]]);
if(!formats.has(clipId)||!/^([a-f0-9]{64})$/.test(version))throw Error('Unknown campaign review');
const token=process.env.GIT_GRANT_TOKEN;
const headers={Accept:'application/vnd.github+json',Authorization:'Bearer '+token,'User-Agent':'tayvoriq-campaign-review'};
const receiptUrl='https://api.github.com/repos/'+repository+'/contents/state/tayvoriq-campaign-telegram/'+version+'.json';

async function readReceipt(){
 const response=await fetch(receiptUrl+'?ref=main',{headers,cache:'no-store'});
 if(response.status===404)return null;
 if(!response.ok)throw Error('Campaign delivery ledger unavailable');
 const f=await response.json();return {sha:f.sha,data:JSON.parse(Buffer.from(f.content,'base64').toString('utf8'))};
}
async function record(state,extra={},sha){
 const data={schema:'tayvoriq-campaign-telegram-v1',clip_id:clipId,version,state,run_id:process.env.GITHUB_RUN_ID,...extra};
 const r=await fetch(receiptUrl,{method:'PUT',headers,body:JSON.stringify({branch:'main',message:'Record Scientu private review delivery '+state,
  ...(sha?{sha}:{}),content:Buffer.from(JSON.stringify(data,null,2)+'\n').toString('base64')})});
 if(!r.ok)throw Error('Could not confirm campaign receipt '+r.status);return (await r.json()).content.sha;
}
async function main(){
 const previous=await readReceipt();
 if(previous?.data.state==='DELIVERED'){console.log('Campaign already delivered, Telegram receipt '+previous.data.message_id);return;}
 if(previous?.data.state==='SENDING')throw Error('A previous Telegram send is awaiting reconciliation');
 const link=new URL(await createControlLink({GITHUB_TOKEN:token}));
 const access=new URLSearchParams(link.hash.slice(1)).get('access');
 const session=await fetch(origin+'/api/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({access_token:access})});
 if(!session.ok||!(await session.json()).authenticated)throw Error('The control center did not confirm the project session');
 const cookie=(session.headers.get('set-cookie')||'').split(';')[0];
 if(!cookie.startsWith('tayvoriq_operator_session='))throw Error('Control center session unavailable');
 const requestHeaders={Cookie:cookie,'Content-Type':'application/json'};
 const list=await fetch(origin+'/api/social-start',{method:'POST',headers:requestHeaders,body:JSON.stringify({operation:'portfolio_campaign_list'})});
 if(!list.ok)throw Error('Campaign status unavailable');
 const row=(await list.json()).reviews?.find(v=>v.clip_id===clipId&&v.version===version);
 if(!row||row.state!=='PENDING')throw Error('The requested version is no longer an open review');
 const media=new URL('/api/social-start',origin);media.searchParams.set('campaign_media',clipId);media.searchParams.set('version',version);
 const head=await fetch(media,{method:'HEAD',headers:{Cookie:cookie}});const size=Number(head.headers.get('content-length'));
 if(!head.ok||!Number.isSafeInteger(size)||size<=0||size>48_000_000)throw Error('Unavailable master in Control Center');
 const chunks=[];
 for(let start=0;start<size;start+=1000000){
  const end=Math.min(size-1,start+999999);
  const r=await fetch(media,{headers:{Cookie:cookie,Range:'bytes='+start+'-'+end}});
  if(r.status!==206||r.headers.get('content-range')!=='bytes '+start+'-'+end+'/'+size)throw Error('Master range verification failed');
  const bytes=Buffer.from(await r.arrayBuffer());if(bytes.length!==end-start+1)throw Error('Incomplete master range');chunks.push(bytes);
 }
 const master=Buffer.concat(chunks);if(createHash('sha256').update(master).digest('hex')!==version)throw Error('Master digest mismatch');
 link.pathname='/portfolios/scientu';link.searchParams.set('fassung',version);
 const protectedUrl=link.href;
 const keyboard={inline_keyboard:[[{text:'Freigeben oder Änderung anfordern',web_app:{url:protectedUrl}}],[{text:'Im Control Center öffnen',url:protectedUrl}]]};
 const entry=new FormData();entry.set('chat_id',process.env.TELEGRAM_CHAT_ID);
 entry.set('video',new Blob([master],{type:'video/mp4'}),'SCIENTU-Markenfilm-DE.mp4');
 const [label,width,height]=formats.get(clipId);
 entry.set('width',String(width));entry.set('height',String(height));entry.set('duration',String(Math.round(Number(input.seconds))));
 entry.set('supports_streaming','true');entry.set('protect_content','true');
 entry.set('caption','SCIENTU · '+input.title+'\nDeutscher Markenfilm · '+input.seconds+' Sekunden · '+label+'\n\nHier kannst du den Film ansehen und diese Fassung freigeben oder mit Begründung zurückgeben. Eine Freigabe erteilt keine Veröffentlichung.');
 entry.set('reply_markup',JSON.stringify(keyboard));
 const claim=await record('SENDING',{size},previous?.sha);
 const res=await fetch('https://api.telegram.org/bot'+process.env.TELEGRAM_BOT_TOKEN+'/sendVideo',{method:'POST',body:entry});
 const out=await res.json();
 if(!res.ok||out.ok!==true){await record('FAILED',{code:res.status},claim);throw Error('Telegram rejected the private review '+res.status+' '+String(out.description||'').replace(/https?:\S+/g,'[link]').slice(0,95));}
 const msg=out.result;
 if(!Number.isSafeInteger(msg?.message_id)||String(msg.chat?.id)!==process.env.TELEGRAM_CHAT_ID||msg.chat?.type!=='private'||!msg.video?.file_id)throw Error('Telegram did not confirm a private video message');
 const native=msg.reply_markup?.inline_keyboard?.flat().some(b=>b.web_app?.url===protectedUrl);
 if(!native)throw Error('Telegram did not confirm the in-chat review button');
 await record('DELIVERED',{message_id:msg.message_id,telegram_video_seconds:msg.video.duration,size,sha256:version,in_chat_review:true,
   received_at:new Date(msg.date*1000).toISOString()},claim);
 console.log('SCIENTU_TELEGRAM_RECEIPT '+JSON.stringify({message_id:msg.message_id,seconds:msg.video.duration,size,in_chat_review:native,sha256:version}));
}
await main();
