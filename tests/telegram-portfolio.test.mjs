import {test} from 'node:test';
import assert from 'node:assert/strict';
import worker from '../infra/telegram-approval-worker-v7.js';

const run = 48023565410;
const env = {TELEGRAM_WEBHOOK_SECRET:'secret', TELEGRAM_CHAT_ID:'91', TELEGRAM_BOT_TOKEN:'test',
  GITHUB_REPOSITORY:'owner/project', GITHUB_TOKEN:'test'};
const video = {run_id:run, request_id:'story-bertha', source_context_sha256:'a'.repeat(64), status:'HELD',
  publish_allowed:false, parked_at:'2026-12-08T09:12:27Z'};
const decision = {schema:'tayvoriq-artifact-approval', review_id:String(run),
  request_id:video.request_id, source_context_sha256:video.source_context_sha256, state:'HELD'};

function command(text, {secret='secret', user=91, chat=91, type='private'}={}) {
  return new Request('https://worker.example/telegram', {method:'POST',
    headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({update_id:41,message:{text,message_id:7,from:{id:user,is_bot:false},chat:{id:chat,type}}})});
}

function setup(t, overrides={}) {
  const calls = [];
  let cutDecision;
  t.mock.method(globalThis, 'fetch', async (url, opts) => {
    calls.push({url, body:opts.body?JSON.parse(opts.body):null});
    if(url.endsWith('/dispatches'))return new Response(null,{status:overrides.dispatchStatus||204});
    if(url.endsWith('/sendMessage')||url.endsWith('/answerCallbackQuery')
      ||url.endsWith('/editMessageReplyMarkup'))return Response.json({ok:true});
    if(url.includes('tayvoriq-portfolio-cut-decisions/')){
      if(opts.method==='PUT'){
        if(cutDecision)return new Response(null,{status:422});
        cutDecision=JSON.parse(atob(JSON.parse(opts.body).content));
        return Response.json({}, {status:201});
      }
      return cutDecision?Response.json(cutDecision):new Response(null,{status:404});
    }
    if(url.includes('tayvoriq-portfolio-backlog.json'))return Response.json({
      schema:'tayvoriq-portfolio-backlog-v1',batches:[{items:overrides.cuts||[]}]});
    if(url.includes('tayvoriq-ready-portfolio.json'))return Response.json({
      schema:'tayvoriq-ready-portfolio-v1', videos:overrides.videos||[video]});
    if(url.includes('tayvoriq-artifact-decisions'))return Response.json(overrides.decision||decision);
    if(url.includes('tayvoriq-publications'))return overrides.publication?Response.json(overrides.publication):new Response(null,{status:404});
    if(url.includes('tayvoriq-video-archive'))return Response.json({schema:'tayvoriq-video-archive-v1',records:[]});
    throw Error('unexpected URL');
  });
  return {calls, dispatch:()=>calls.filter(x=>x.url.endsWith('/dispatches')).map(x=>x.body),
    reply:()=>calls.find(x=>x.url.endsWith('/sendMessage'))?.body.text};
}

test('Telegram opens the selected parked episode without a browser session',async t=>{
  const {dispatch,reply}=setup(t);
  for(const text of ['/start vorrat_'+run,'/abruf '+run]) {
    assert.equal((await worker.fetch(command(text),env)).status,200);
  }
  assert.equal(dispatch().length,2);
  assert.deepEqual(dispatch()[0],dispatch()[1]);
  assert.deepEqual(dispatch()[0],{event_type:'tayvoriq_ready_portfolio',
    client_payload:{id:'telegram-stock-'+run+'-'+Date.parse(video.parked_at),operation:'resume',
      request_id:video.request_id,run_id:run,actor:'telegram'}});
  assert.match(reply(),/Abruf angefordert/);
});

test('a different Telegram user, a group or a missing webhook signature cannot request a video',async t=>{
  const {calls}=setup(t);
  for(const settings of [{user:92},{chat:92},{type:'group'}]) {
    assert.equal(await (await worker.fetch(command('/abruf '+run,settings),env)).text(),'ignored');
  }
  assert.equal((await worker.fetch(command('/abruf '+run,{secret:'invalid'}),env)).status,401);
  assert.deepEqual(calls,[]);
});

test('a confirmed existing copy and a publication receipt never trigger another dispatch',async t=>{
  const copy={request_key:'existing-key',status:'DELIVERED',buttons_confirmed:true,message_id:12};
  const overrides={videos:[{...video,status:'AWAITING_TELEGRAM',recall_key:copy.request_key}],
    decision:{...decision,state:'PENDING',telegram_review_copies:[copy]}};
  const {dispatch,reply,calls}=setup(t,overrides);
  await worker.fetch(command('/abruf '+run),env);
  assert.match(reply(),/bereits zur Freigabe/);
  calls.length=0;overrides.publication={state:'YOUTUBE_PUBLISHED'};
  await worker.fetch(command('/abruf '+run),env);
  assert.match(reply(),/bereits verlassen/);
  assert.deepEqual(dispatch(),[]);
});

test('a failed dispatch does not claim delivery or acceptance',async t=>{
  const {reply}=setup(t,{dispatchStatus:503});
  await worker.fetch(command('/abruf '+run),env);
  assert.match(reply(),/nicht bestätigt/);
});

test('a filed preview queues its exact MP4 only for the owner',async t=>{
  const sha256='b'.repeat(64),id='chiba-monorail-v2';
  const {dispatch,reply,calls}=setup(t,{cuts:[{state:'CUT_READY',placement:'VIDEOVORRAT',
    telegram_preview:{id,sha256,studio_commit:'c'.repeat(40)}}]});
  const text='/start schnitt_'+id;
  assert.equal((await worker.fetch(command(text,{secret:'invalid'}),env)).status,401);
  assert.equal(await (await worker.fetch(command(text,{user:92}),env)).text(),'ignored');
  assert.deepEqual(calls,[]);
  assert.equal((await worker.fetch(command(text),env)).status,200);
  assert.deepEqual(dispatch(),[{event_type:'tayvoriq_telegram_cut',client_payload:{id,sha256,update_id:41}}]);
  assert.match(reply(),/Schnittfassung kommt/);
  calls.length=0;
  await worker.fetch(command('/start schnitt_chiba-monorail-v1'),env);
  assert.deepEqual(dispatch(),[]);
  assert.match(reply(),/gerade nicht im Videovorrat/);
});

test('only the owner can record one decision on the exact draft without a publication dispatch',async t=>{
  const id='chiba-monorail-v2',sha256='d'.repeat(64);
  const {calls,dispatch}=setup(t,{cuts:[{state:'CUT_READY',placement:'VIDEOVORRAT',
    telegram_preview:{id,sha256,studio_commit:'c'.repeat(40)}}]});
  const callback=(action,{secret='secret',user=91,cut=id}={})=>new Request('https://worker.example/telegram',{
    method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({callback_query:{
      id:'cb',data:'tcut:'+action+':'+cut,from:{id:user,is_bot:false},
      message:{message_id:7,from:{is_bot:true},chat:{id:91,type:'private'}}
    }})
  });
  assert.equal((await worker.fetch(callback('ok',{secret:'bad'}),env)).status,401);
  assert.equal(await (await worker.fetch(callback('ok',{user:92}),env)).text(),'ignored');
  assert.deepEqual(calls,[]);
  await worker.fetch(callback('ok',{cut:'chiba-monorail-v1'}),env);
  assert.equal(calls.some(x=>x.body?.content),false);
  calls.length=0;
  await worker.fetch(callback('no'),env);
  assert.deepEqual(calls.find(x=>x.url.endsWith('/editMessageReplyMarkup')).body.reply_markup.inline_keyboard[0][0],
    {text:'Stimme oder Ton',callback_data:'tcut:voice:'+id});
  assert.equal(calls.some(x=>x.body?.content),false);
  await worker.fetch(callback('voice'),env);
  const decisions=calls.filter(x=>x.body?.content);
  const saved=JSON.parse(atob(decisions[0].body.content));
  assert.deepEqual([saved.id,saved.sha256,saved.state,saved.reason,saved.publication_authorized],
    [id,sha256,'REJECTED','voice',false]);
  await worker.fetch(callback('ok'),env);
  assert.equal(calls.filter(x=>x.body?.content).length,1);
  assert.deepEqual(dispatch(),[]);
});
