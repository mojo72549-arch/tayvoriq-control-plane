import test from 'node:test';
import assert from 'node:assert/strict';
import {projectCouncil} from '../infra/editorial-council-view.js';
import {editorialTelegram} from '../infra/telegram-editorial.js';
const sha='a'.repeat(64),evidence='b'.repeat(64);
const request={request_id:'slot-20261202-evening',golden_path_run_id:12,selection_id:'20261202-evening-agentv2',source_context_sha256:sha,
  topic:'Belegtes Thema',editorial_council:{schema:'tayvoriq-editorial-council-v1',selection_id:'20261202-evening-agentv2',
    source_context_sha256:sha,evidence_sha256:evidence,advisory_only:true,quality_verified:false,can_publish:false,
    quality_gates_weakened:false,independent_model_verification:false,status:'PARTIAL',messages:[{
      role:'source_analyst',model:'test-model',verdict:'CONCERN',recommendation:'Belege prüfen',
      parent_message_sha256:null,input_evidence_sha256:evidence,message_sha256:'c'.repeat(64),source_ids:['S1'],open_issues:['Zahl offen'] }]}};
const owner={request_id:request.request_id,golden_path_run_id:12,source_context_sha256:sha};
test('only an exact bound advisory can be displayed',()=>{
  assert.equal(projectCouncil(request,owner).messages[0].label,'Quellenagent');
  assert.equal(projectCouncil(request,{...owner,golden_path_run_id:13}),null);
  assert.equal(projectCouncil({...request,editorial_council:{...request.editorial_council,quality_verified:true}},owner),null);
});
test('Telegram exposes actual advisory, not a quality pass',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test'};
  const sent=[];
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){sent.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:1}});}
    if(url.includes('active-production-request'))return Response.json(owner);
    return Response.json(request);
  });
  const req=(chat=42,secret='secret')=>new Request('https://worker.test/',{method:'POST',
    headers:{'X-Telegram-Bot-Api-Secret-Token':secret},body:JSON.stringify({message:{chat:{id:chat},text:'/redaktion'}})});
  assert.equal(await editorialTelegram(req(42,'wrong'),env),null);
  await editorialTelegram(req(7),env);assert.equal(sent.length,0);
  await editorialTelegram(req(),env);assert.equal(sent.length,1);assert.match(sent[0].text,/Quellenagent/);
  assert.match(sent[0].text,/Nur Empfehlungen/);
});
