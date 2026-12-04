import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
const video=Buffer.from('a private range-served campaign master');
const version=createHash('sha256').update(video).digest('hex');
const clip_id='scientu-markenspot';
const origin='https://tayvoriq-control-center.vercel.app';
function json(data,status=200,headers={}){return new Response(JSON.stringify(data),{status,headers});}
async function run(mode,formatId=clip_id){
 const previous=global.fetch,ops=[],states=[];let buttons,claim;
 process.env.CAMPAIGN_INPUT=JSON.stringify({clip_id:formatId,version,title:'Testfassung',seconds:'44'});
 process.env.GIT_GRANT_TOKEN='fixture';process.env.TELEGRAM_BOT_TOKEN='fixture';process.env.TELEGRAM_CHAT_ID='135';
 global.fetch=async(value,init={})=>{
  const u=new URL(String(value));ops.push([u.hostname,u.pathname,init.method||'GET']);
  if(u.pathname.includes('/state/tayvoriq-campaign-telegram/')){
   if(!init.method)return mode==='delivered'?json({sha:'saved',content:Buffer.from(JSON.stringify({state:'DELIVERED',message_id:21})).toString('base64')}):json({},404);
   const item=JSON.parse(init.body);const r=JSON.parse(Buffer.from(item.content,'base64'));states.push(r.state);const sha='id'+states.length;
   if(states.length===2)assert.equal(item.sha,claim);claim=sha;return json({content:{sha}});
  }
  if(u.pathname.includes('/state/tayvoriq-operator-access/'))return json({content:{sha:'grant'}});
  if(u.href===origin+'/api/session')return json({authenticated:true},200,{'set-cookie':'tayvoriq_operator_session=test; Secure'});
  if(u.pathname==='/api/social-start'&&init.method==='POST')return json({reviews:[{clip_id:formatId,state:'PENDING',version:mode==='stale'?'other':version}]});
  if(u.pathname==='/api/social-start'&&init.method==='HEAD')return new Response(null,{status:200,headers:{'content-length':String(video.length)}});
  if(u.pathname==='/api/social-start'&&init.headers.Range)return new Response(mode==='tampered'?Buffer.alloc(video.length):video,
    {status:206,headers:{'content-range':'bytes 0-'+(video.length-1)+'/'+video.length}});
  if(u.hostname==='api.telegram.org'&&u.pathname.endsWith('/sendVideo')){
   assert.equal(init.body.get('chat_id'),'135');assert.equal(init.body.get('width'),formatId.endsWith('-quer')?'1920':'1080');assert.deepEqual(Buffer.from(await init.body.get('video').arrayBuffer()),video);
   buttons=JSON.parse(init.body.get('reply_markup'));const target=new URL(buttons.inline_keyboard[0][0].web_app.url);
   assert.equal(target.origin,origin);assert.equal(target.pathname,'/portfolios/scientu');assert.equal(target.searchParams.get('fassung'),version);
   assert.equal(new URLSearchParams(target.hash.slice(1)).get('access').length,43);
   return json({ok:true,result:{message_id:21,chat:{type:'private',id:135},date:1760000000,video:{file_id:'v',duration:44},reply_markup:buttons}});
  }
  throw Error('Unexpected request '+u.pathname);
 };
 try{
  const result=import('../infra/campaign-telegram.mjs?case='+mode+formatId);
  if(['stale','tampered'].includes(mode))await assert.rejects(result);else await result;
  assert.equal(ops.filter(o=>o[0]==='api.telegram.org').length,mode==='deliver'?1:0);
  assert.deepEqual(states,mode==='deliver'?['SENDING','DELIVERED']:[]);
 }finally{global.fetch=previous;}
}
for(const mode of ['deliver','delivered','stale','tampered'])
 test('private campaign review '+mode,()=>run(mode));

for(const target of ['scientu-markenspot-quer','scientu-markenspot-kurz'])
 test('private campaign format '+target,()=>run('deliver',target));
