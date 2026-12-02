// Read-only operator command. Never uploads, changes policy or estimates metrics.
const ROOT='https://raw.githubusercontent.com/mojo72549-arch/tayvoriq-control-plane/main/';
const labels={READY:'Aktuelle öffentliche Daten erfasst',PARTIAL:'Nur teilweise verfügbar',
 API_KEY_REQUIRED:'YouTube-Datenzugang fehlt',ARCHIVE_UNAVAILABLE:'Archiv nicht erreichbar',
 NO_VERIFIED_VIDEOS:'Keine bestätigten Videos',UNAVAILABLE:'Datenabruf nicht bestätigt'};
export async function performanceTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
      request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  if(!/^\/(performance|leistung)(?:@\w+)?$/.test(String(update.message?.text||'').trim()))return null;
  if(String(update.message?.chat?.id||'')!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  let text='TAYVORIQ · Performance\nNoch keine verifizierten Messdaten verfügbar.';
  try{
    const response=await fetch(ROOT+'state/tayvoriq-public-performance.json',{cache:'no-store'});
    if(!response.ok)throw Error('performance_not_available');
    const data=await response.json();
    if(data.schema!=='tayvoriq-public-performance-v1')throw Error('performance_schema_invalid');
    const entries=Object.values(data.records||{}).filter(r=>r.latest&&Number.isSafeInteger(r.latest.metrics?.views))
      .sort((a,b)=>Date.parse(b.latest.published_at)-Date.parse(a.latest.published_at)).slice(0,6);
    text='TAYVORIQ · YouTube-Performance\n'+(labels[data.status]||'Status unklar')+
      '\nLetzte Prüfung: '+(data.checked_at||'unbekannt')+
      '\n'+entries.map(r=>String(r.title||'Video').slice(0,90)+': '+r.latest.metrics.views+' Aufrufe · Messung nach '+Math.round(r.latest.age_hours)+' h · Stand '+r.latest.observed_at).join('\n')+
      '\n\nVergleichbare Beobachtungsfenster:';
    for(const [hours,groups] of Object.entries(data.matched_windows||{})){
      const line=Object.entries(groups).map(([name,value])=>(name==='story'?'Story':'Sonstige')+' Median '+value.median_views+' (n='+value.n+')').join(' / ');
      if(line)text+='\n'+hours+' h: '+line;
    }
    text+='\n\nÖffentliche Aufrufe sind keine Engaged Views. TikTok, Bindung und neue Abos sind hier noch nicht gemessen. Keine automatische Strategieänderung.';
  }catch{}
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/sendMessage',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({chat_id:env.TELEGRAM_CHAT_ID,text:text.slice(0,3900)})});
  const body=await response.json();
  if(!response.ok||!body.ok)return new Response('performance delivery unconfirmed',{status:502});
  return new Response('performance delivered');
}
