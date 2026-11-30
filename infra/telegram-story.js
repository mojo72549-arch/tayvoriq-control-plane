const REPO='mojo72549-arch/tayvoriq-control-plane';

async function telegram(env,method,body){
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/'+method,
    {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result=await response.json();
  if(!response.ok||!result.ok)throw Error('story_telegram_unconfirmed');
  return result.result;
}

export async function storyTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
    request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  const callback=update.callback_query,message=update.message||callback?.message;
  const chat=String(message?.chat?.id||'');
  const command=/^\/(?:geschichte|story)(?:@\w+)?$/.test(String(update.message?.text||'').trim());
  const match=String(callback?.data||'').match(/^tayvoriq:story:([a-z0-9-]{3,40})$/);
  if(!command&&!match)return null;
  if(chat!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  const raw='https://raw.githubusercontent.com/'+REPO+'/main/';
  const get=async path=>{
    const response=await fetch(raw+path,{headers:{'Cache-Control':'no-cache'}});
    if(!response.ok)throw Error('story_catalog_unavailable');
    return response.json();
  };
  try{
    const profile=await get('config/tayvoriq-story-profile.json');
    if(!profile.enabled)throw Error('story_profile_not_ready');
    if(command){
      for(const id of profile.episodes){
        const episode=await get('config/story-episodes/'+id+'.json');
        await telegram(env,'sendMessage',{chat_id:chat,text:episode.title+'\n\n'+episode.question+
          '\nGeplant etwa '+episode.target_duration+' Sekunden.\n\n'+episode.sources.map(s=>s.publisher+'\n'+s.url).join('\n\n'),
          reply_markup:{inline_keyboard:[[{text:'Thema freigeben und produzieren',callback_data:'tayvoriq:story:'+id}]]}});
      }
      return new Response('story choices delivered');
    }
    if(!profile.episodes.includes(match[1]))throw Error('story_episode_changed');
    const id='telegram-story-'+message.message_id;
    const path='state/story-intents/'+id+'.json';
    const payload={action_id:id,episode_id:match[1],requested_via:'telegram_callback',
      telegram_message_id:message.message_id,requested_at:new Date().toISOString()};
    const response=await fetch('https://api.github.com/repos/'+REPO+'/contents/'+path,
      {method:'PUT',headers:{Authorization:'Bearer '+env.GITHUB_TOKEN,Accept:'application/vnd.github+json','Content-Type':'application/json','User-Agent':'tayvoriq-story'},
       body:JSON.stringify({branch:'main',message:'Approve story from Telegram',content:btoa(JSON.stringify(payload))})});
    if(!response.ok){
      if(![409,422].includes(response.status))throw Error('story_queue_unavailable');
      const prior=await get(path);
      if(prior.action_id!==id||prior.episode_id!==match[1]||prior.telegram_message_id!==message.message_id)throw Error('story_action_changed');
    }
    await telegram(env,'answerCallbackQuery',{callback_query_id:callback.id,text:'Themenfreigabe gespeichert. Die Produktion bestätigt ihre Übernahme.'});
    return new Response('story accepted');
  }catch{
    if(callback?.id)await telegram(env,'answerCallbackQuery',{callback_query_id:callback.id,text:'Die Geschichte konnte noch nicht bestätigt werden. Bitte erneut prüfen.',show_alert:true});
    return new Response('story unavailable');
  }
}
