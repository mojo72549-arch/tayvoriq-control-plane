// Re-send the current immutable review without re-rendering or authorizing publication.
import {createControlLink} from './tayvoriq-control-access.js';
import {portfolioReviewPointer} from './portfolio-review-binding.js';
const pointerPath='.github/state/tayvoriq-active-production-request.json';
const decode=file=>JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(file.content.replace(/\s/g,'')),c=>c.charCodeAt(0))));
const encode=data=>btoa(Array.from(new TextEncoder().encode(JSON.stringify(data,null,2)+'\n'),c=>String.fromCharCode(c)).join(''));
async function repo(env,path,body){
  const response=await fetch('https://api.github.com/repos/'+env.GITHUB_REPOSITORY+'/contents/'+path+(body?'':'?ref=main'),{
    method:body?'PUT':'GET',headers:{Authorization:'Bearer '+env.GITHUB_TOKEN,Accept:'application/vnd.github+json',
      'Content-Type':'application/json','User-Agent':'tayvoriq-telegram-review'},...(body?{body:JSON.stringify(body)}:{cache:'no-store'})});
  if(!response.ok)throw Error('REVIEW_STATE_UNAVAILABLE');
  const file=await response.json();return body?file:{sha:file.sha,data:decode(file)};
}
async function telegram(env,method,body){
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/'+method,{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json();
  if(method==='editMessageReplyMarkup'&&response.status===400&&String(data.description||'').toLowerCase().startsWith('bad request: message is not modified'))return {};
  if(!response.ok||data.ok!==true)throw Error('TELEGRAM_REVIEW_UNCONFIRMED');
  return data.result;
}
export async function deliverCurrentReview(env,key,expected={}){
  if(!/^[A-Za-z0-9._:-]{1,100}$/.test(key||''))throw Error('INVALID_REVIEW_REQUEST');
  let pointer=(await repo(env,pointerPath)).data;
  if(expected.run_id&&(pointer.state!=='COMPLETED'||String(pointer.golden_path_run_id)!==String(expected.run_id))){
    if(!/^\d{1,20}$/.test(String(expected.run_id)))throw Error('INVALID_REVIEW_REQUEST');
    const [stock,decision]=await Promise.all([repo(env,'state/tayvoriq-ready-portfolio.json'),
      repo(env,'.automation/tayvoriq-artifact-decisions/'+expected.run_id+'.json')]);
    pointer=portfolioReviewPointer(stock.data,decision.data);
    if(!pointer)throw Error('REVIEW_CHANGED');
  }
  const rid=String(pointer.golden_path_run_id||'');
  if(pointer.schema!=='tayvoriq-active-production-request-v1'||pointer.state!=='COMPLETED'||!/^\d{1,20}$/.test(rid)
      ||!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(pointer.request_id||''))throw Error('NO_PENDING_REVIEW');
  if((expected.request_id&&expected.request_id!==pointer.request_id)||(expected.run_id&&String(expected.run_id)!==rid))throw Error('REVIEW_CHANGED');
  const path='.automation/tayvoriq-artifact-decisions/'+rid+'.json';
  const [file,request,delivery]=await Promise.all([repo(env,path),repo(env,'requests/'+pointer.request_id+'.json'),
    repo(env,'run-status/contabo/review-deliveries/'+rid+'.json')]);
  const binding=file.data,row=delivery.data,receipt=request.data.production_completion;
  if(binding.schema!=='tayvoriq-artifact-approval'||binding.state!=='PENDING'||String(binding.review_id)!==rid
      ||binding.request_id!==pointer.request_id||!pointer.source_context_sha256||binding.source_context_sha256!==pointer.source_context_sha256
      ||request.data.request_id!==pointer.request_id||request.data.source_context_sha256!==pointer.source_context_sha256
      ||receipt?.state!=='REVIEW_READY'||String(receipt.golden_path_run_id)!==rid||receipt.quality_gates_weakened!==false
      ||binding.telegram_message_id!==receipt.telegram_message_id||row.message_id!==receipt.telegram_message_id
      ||row.status!=='DELIVERED'||row.request_id!==pointer.request_id||row.source_context_sha256!==pointer.source_context_sha256
      ||String(row.controller_run_id)!==rid||typeof row.file_id!=='string'||!row.file_id
      ||!['index.html','short_youtube.mp4','short_tiktok.mp4'].every(name=>/^[a-f0-9]{64}$/.test(binding.files_sha256?.[name]||'')
        &&binding.files_sha256[name]===row.files_sha256?.[name]))throw Error('NO_PENDING_REVIEW');
  let copy=binding.telegram_review_copies?.find(item=>item.request_key===key);
  if(copy?.status==='DELIVERED'&&copy.buttons_confirmed===true)return {review_id:rid,message_id:copy.message_id,buttons_confirmed:true};
  if(!copy){
    const controlLink=await createControlLink(env);
    const sent=await telegram(env,'sendVideo',{chat_id:env.TELEGRAM_CHAT_ID,video:row.file_id,supports_streaming:true,
      caption:('🎬 Dein Video wartet auf deine Freigabe\n\n'+(request.data.topic||'Aktuelle Videofassung')+
        '\n\n✅ Freigeben startet den öffentlichen YouTube-Upload.\n❌ Ablehnen fragt nach dem Grund.\n\nFassung '+rid).slice(0,1000)});
    if(!Number.isSafeInteger(sent?.message_id)||sent.message_id<=0||String(sent.chat?.id)!==String(env.TELEGRAM_CHAT_ID))throw Error('TELEGRAM_REVIEW_UNCONFIRMED');
    copy={request_key:key,message_id:sent.message_id,sent_at:new Date().toISOString(),chat_id:String(sent.chat.id),
      bot_username:sent.from?.username||null,status:'SENT',buttons_confirmed:false};
    await repo(env,path,{branch:'main',sha:file.sha,message:'Deliver current Telegram review '+rid,
      content:encode({...binding,telegram_review_copies:[...(binding.telegram_review_copies||[]).slice(-19),copy]})});
    await telegram(env,'sendMessage',{chat_id:env.TELEGRAM_CHAT_ID,protect_content:true,
      text:'Dein Video steht direkt darüber. Über diesen persönlichen Zugang kannst du es auch im Control Center freigeben oder mit Begründung ablehnen. Der Link gilt 24 Stunden; dein angemeldetes Gerät bleibt bis zu 30 Tage verbunden.',
      reply_markup:{inline_keyboard:[[{text:'Control Center öffnen',url:controlLink}]]}});
  }
  // The alias is stored first; only then expose buttons that can decide this exact review.
  await telegram(env,'editMessageReplyMarkup',{chat_id:env.TELEGRAM_CHAT_ID,message_id:copy.message_id,reply_markup:{inline_keyboard:[[
    {text:'✅ Freigeben & YouTube-Upload',callback_data:'tayvoriq:artifact:approve:'+rid},
    {text:'❌ Ablehnen',callback_data:'tayvoriq:artifact:reject:'+rid}]]}});
  const latest=await repo(env,path);
  if(latest.data.telegram_review_copies?.some(item=>item.request_key===key)){
    const confirmed={...copy,status:'DELIVERED',buttons_confirmed:true,confirmed_at:new Date().toISOString()};
    await repo(env,path,{branch:'main',sha:latest.sha,message:'Confirm actionable Telegram review '+rid,
      content:encode({...latest.data,telegram_review_copies:latest.data.telegram_review_copies.map(item=>item.request_key===key?confirmed:item)})});
  }
  return {review_id:rid,message_id:copy.message_id,buttons_confirmed:true};
}
export async function currentReview(request,env){
  if(request.method!=='POST')return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  if(!/^\/(?:review|freigabe|video)(?:@\w+)?$/i.test(String(update.message?.text||'').trim()))return null;
  if(!env.TELEGRAM_WEBHOOK_SECRET||request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return new Response('unauthorized',{status:401});
  if(String(update.message.chat?.id)!==String(env.TELEGRAM_CHAT_ID)||update.message.chat?.type!=='private')return new Response('ignored');
  if(!Number.isSafeInteger(update.update_id))return new Response('invalid update',{status:400});
  try{await deliverCurrentReview(env,'telegram-'+update.update_id);return new Response('review delivered');}
  catch{await telegram(env,'sendMessage',{chat_id:env.TELEGRAM_CHAT_ID,text:'Das offene Video konnte gerade nicht erneut zugestellt werden oder wurde bereits entschieden. Mit /review kannst du den aktuellen Stand erneut abrufen.'});return new Response('review unavailable');}
}

