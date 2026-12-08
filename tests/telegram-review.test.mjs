import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../infra/telegram-approval-worker-v7.js';
import {deliverCurrentReview} from '../infra/telegram-review.js';
const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test',GITHUB_TOKEN:'test',GITHUB_REPOSITORY:'team/repo'};
const hash='a'.repeat(64),files=Object.fromEntries(['index.html','short_youtube.mp4','short_tiktok.mp4'].map(x=>[x,hash]));
function fixture(t){
  const pointer={schema:'tayvoriq-active-production-request-v1',state:'COMPLETED',request_id:'story-one',source_context_sha256:hash,golden_path_run_id:100};
  let binding={schema:'tayvoriq-artifact-approval',state:'PENDING',review_id:'100',request_id:pointer.request_id,
    source_context_sha256:hash,telegram_message_id:123,files_sha256:files};
  const delivery={status:'DELIVERED',request_id:pointer.request_id,source_context_sha256:hash,
    controller_run_id:100,message_id:123,file_id:'verified-file',files_sha256:files};
  const request={request_id:pointer.request_id,source_context_sha256:hash,topic:'Unsere Uhrzeit',production_completion:{
    state:'REVIEW_READY',golden_path_run_id:100,quality_gates_weakened:false,telegram_message_id:123}};
  const inventory={schema:'tayvoriq-ready-portfolio-v1',videos:[]};
  const calls=[],writes=[];let version='version-1';let failWrite=false;
  const content=data=>Response.json({encoding:'base64',sha:version,content:Buffer.from(JSON.stringify(data)).toString('base64')});
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    const body=options.body?JSON.parse(options.body):null;calls.push({url,body});
    if(url.endsWith('?ref=main'))return content(url.includes('active-production-request')?pointer:
      url.includes('ready-portfolio.json')?inventory:url.includes('/requests/')?request:url.includes('review-deliveries')?delivery:binding);
    if(url.endsWith('.json')&&options.method==='PUT'){
      if(url.includes('/tayvoriq-operator-access/'))return Response.json({content:{sha:'grant-version'}});
      assert.equal(body.sha,version);if(failWrite)return new Response('',{status:409});
      binding=JSON.parse(Buffer.from(body.content,'base64').toString());version+='x';writes.push(binding);return Response.json({});
    }
    if(url.endsWith('/sendVideo')){
      assert.equal(body.video,'verified-file');assert.equal(body.reply_markup,undefined);
      return Response.json({ok:true,result:{message_id:200,chat:{id:42},from:{username:'test_review_bot'}}});
    }
    if(url.endsWith('/editMessageReplyMarkup')&&body.reply_markup.inline_keyboard.length){
      assert.ok(binding.telegram_review_copies.some(row=>row.message_id===body.message_id),'persist alias before enabling buttons');
    }
    if(url.includes('api.telegram.org'))return Response.json({ok:true,result:{message_id:201}});
    throw Error('Unexpected request');
  });
  return {pointer,delivery,request,inventory,calls,writes,get binding(){return binding;},set failWrite(v){failWrite=v;}};
}
function webhook(data,secret='secret',chat=42){
  return new Request('https://worker.example/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({update_id:99,message:{chat:{id:chat,type:'private'},text:'/review'},...data})});
}
test('/review delivers the real current video once and activates bound decision buttons',async t=>{
  const f=fixture(t);
  assert.equal((await worker.fetch(webhook(),env)).status,200);
  assert.equal((await worker.fetch(webhook(),env)).status,200);
  assert.equal(f.calls.filter(x=>x.url.endsWith('/sendVideo')).length,1);
  assert.equal(f.writes.length,2);assert.equal(f.binding.state,'PENDING');assert.equal(f.binding.telegram_message_id,123);
  assert.equal(f.binding.telegram_review_copies[0].status,'DELIVERED');
  assert.equal(f.binding.telegram_review_copies[0].buttons_confirmed,true);
  assert.equal(f.binding.telegram_review_copies[0].chat_id,'42');
  const launch=f.calls.find(x=>x.url.endsWith('/sendMessage')&&x.body.reply_markup);
  assert.match(launch.body.reply_markup.inline_keyboard[0][0].url,/#access=[-_A-Za-z0-9]{43}$/);
  const buttons=f.calls.find(x=>x.url.endsWith('/editMessageReplyMarkup')).body.reply_markup.inline_keyboard[0];
  assert.deepEqual(buttons.map(b=>b.callback_data),['tayvoriq:artifact:approve:100','tayvoriq:artifact:reject:100']);
});
for(const action of ['approve','reject'])test('a registered review copy can '+action+' exactly once',async t=>{
  const f=fixture(t);await deliverCurrentReview(env,'one');
  const callback={callback_query:{id:'clicked',data:'tayvoriq:artifact:'+action+':100',message:{message_id:200,chat:{id:42}}},message:undefined};
  assert.equal((await worker.fetch(webhook(callback),env)).status,200);
  assert.equal(f.binding.state,action==='approve'?'APPROVED':'REJECTED');
  assert.equal((await worker.fetch(webhook(callback),env)).status,409);
  assert.equal(f.writes.length,3);
  if(action==='reject')assert.ok(f.calls.some(x=>x.url.endsWith('/sendMessage')&&x.body.text.includes('Warum')));
});
for(const mutation of [f=>f.pointer.golden_path_run_id=101,f=>f.delivery.files_sha256={...files,'short_youtube.mp4':'b'.repeat(64)},
  f=>f.binding.state='APPROVED',f=>f.request.production_completion.quality_gates_weakened=true]){
  test('changed or already decided evidence never sends a review',async t=>{
    const f=fixture(t);mutation(f);await assert.rejects(deliverCurrentReview(env,'one'),/NO_PENDING_REVIEW/);
    assert.equal(f.calls.filter(x=>x.url.endsWith('/sendVideo')).length,0);
  });
}
test('a concurrent decision prevents new actionable buttons',async t=>{
  const f=fixture(t);f.failWrite=true;await assert.rejects(deliverCurrentReview(env,'one'),/STATE_UNAVAILABLE/);
  assert.equal(f.calls.filter(x=>x.url.endsWith('/editMessageReplyMarkup')).length,0);assert.equal(f.binding.state,'PENDING');
});
test('a queued resend cannot deliver a newer review than the one the user selected',async t=>{
  const f=fixture(t);
  await assert.rejects(deliverCurrentReview(env,'queued-one',{request_id:'different-request',run_id:100}),/REVIEW_CHANGED/);
  assert.equal(f.calls.filter(x=>x.url.includes('api.telegram.org')||x.url.includes('operator-access')).length,0);
});
test('a registered copy cannot approve a superseded request',async t=>{
  const f=fixture(t);await deliverCurrentReview(env,'one');f.pointer.golden_path_run_id=101;
  const callback={callback_query:{id:'clicked',data:'tayvoriq:artifact:approve:100',message:{message_id:200,chat:{id:42}}},message:undefined};
  assert.equal((await worker.fetch(webhook(callback),env)).status,409);assert.equal(f.binding.state,'PENDING');
});
test('wrong webhook secrets and other chats cannot send videos',async t=>{
  const f=fixture(t);assert.equal((await worker.fetch(webhook({},'wrong'),env)).status,401);
  assert.equal((await worker.fetch(webhook({},'secret',43),env)).status,200);assert.equal(f.calls.length,0);
});

for(const action of ['approve','reject'])test('a recalled stock video remains actionable during another production: '+action,async t=>{
  const f=fixture(t),stored=structuredClone(f.pointer);
  f.binding.portfolio_hold={state:'RESUMED'};
  f.inventory.videos.push({status:'AWAITING_TELEGRAM',publish_allowed:false,recall_key:'stock-one',
    request_id:stored.request_id,run_id:100,source_context_sha256:hash,pointer:stored,files_sha256:files});
  Object.assign(f.pointer,{state:'ACTIVE',request_id:'other-production',golden_path_run_id:101});
  await deliverCurrentReview(env,'stock-one',{request_id:stored.request_id,run_id:100});
  const callback={callback_query:{id:'clicked',data:'tayvoriq:artifact:'+action+':100',message:{message_id:200,chat:{id:42}}},message:undefined};
  assert.equal((await worker.fetch(webhook(callback),env)).status,200);
  assert.equal(f.binding.state,action==='approve'?'APPROVED':'REJECTED');
  assert.equal(f.pointer.golden_path_run_id,101);assert.equal(f.pointer.state,'ACTIVE');
});
for(const change of [r=>r.status='HELD',r=>r.files_sha256={...files,'short_youtube.mp4':'b'.repeat(64)},
  r=>r.source_context_sha256='b'.repeat(64),r=>r.publish_allowed=true])test('an invalid stock binding cannot bypass the current-review guard',async t=>{
  const f=fixture(t),stored=structuredClone(f.pointer);f.binding.portfolio_hold={state:'RESUMED'};
  const row={status:'AWAITING_TELEGRAM',publish_allowed:false,recall_key:'stock-one',
    request_id:stored.request_id,run_id:100,source_context_sha256:hash,pointer:stored,files_sha256:files};
  change(row);f.inventory.videos.push(row);Object.assign(f.pointer,{state:'ACTIVE',golden_path_run_id:101});
  await assert.rejects(deliverCurrentReview(env,'stock-one',{request_id:stored.request_id,run_id:100}),/REVIEW_CHANGED/);
  assert.equal(f.calls.filter(x=>x.url.endsWith('/sendVideo')).length,0);
});

