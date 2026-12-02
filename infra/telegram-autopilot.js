// Read-only editorial autopilot report. No new approval or publication action.
const ROOT='https://raw.githubusercontent.com/mojo72549-arch/tayvoriq-control-plane/main/';
const states={HELD:'Wartet auf sicheren Produktionsabschluss',WAITING:'Wartet auf Produktionsfenster',
 PREPARATION_REQUIRED:'Vorbereitung läuft noch nicht vollständig verifiziert',READY_FOR_REVIEW_PRODUCTION:'Geprüfter Produktionskandidat',
 DISABLED:'Autopilot nicht freigegeben'};
const reasons={NO_VERIFIED_UNPUBLISHED_STORY_ROUTE:'Noch keine vollständig geprüfte neue Story-Route',
 PREVIOUS_VIDEO_NOT_VERIFIED_PUBLISHED:'Vorheriges Video noch nicht bestätigt veröffentlicht',
 PRODUCTION_OR_RECOVERY_ACTIVE:'Produktion oder Reparatur besitzt den aktiven Auftrag',
 PRIVATE_VERIFICATION_RUN_NOT_CONFIRMED:'Privater Testlauf noch nicht bestätigt',
 THREE_REQUEST_LIMIT_DURING_RAMP:'Tageslimit der Einführungsphase erreicht',
 RESERVE_EXISTING_EVENING_SLOT:'Abend-Slot bleibt reserviert',
 OUTSIDE_EXTRA_STORY_WINDOW:'Außerhalb des zusätzlichen Story-Fensters'};
export async function autopilotTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
      request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  if(!/^\/autopilot(?:@\w+)?$/.test(String(update.message?.text||'').trim()))return null;
  if(String(update.message?.chat?.id||'')!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  let text='TAYVORIQ · Autopilot\nNoch kein bestätigter Scheduler-Zustand verfügbar. Keine Produktionszusage.';
  try{
    const response=await fetch(ROOT+'state/tayvoriq-editorial-autopilot.json',{cache:'no-store'});
    if(!response.ok)throw Error('autopilot_status_unavailable');
    const data=await response.json();
    if(data.schema!=='tayvoriq-editorial-autopilot-state-v1'||data.publication_authorized!==false)throw Error('autopilot_status_invalid');
    text='TAYVORIQ · Autopilot\n'+(states[data.state]||'Status unklar')+'\n'+(reasons[data.reason]||data.reason||'')+
      '\nStand: '+(data.checked_at||'unbekannt')+'\nAngelegte Aufträge am '+data.berlin_date+': '+data.requests_today+
      '\nZiel: 2, optional 3. Vier erst nach Kapazitätsnachweis.'+
      '\n\n'+(data.preparation_queue||[]).slice(0,6).map(row=>String(row.title||row.episode_id).slice(0,120)+
      ' · '+(row.state==='VERIFIED_READY'?'geprüft':'Vorbereitung erforderlich')+(row.source_research_state==='DRAFT_AVAILABLE'?' · Quellenentwurf vorhanden':'')).join('\n')+
      '\n\nDeine Freigabe: erst das fertige, geprüfte Video. Keine zusätzliche Themenfreigabe für automatisch zugelassene Aufträge.';
  }catch{}
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/sendMessage',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({chat_id:env.TELEGRAM_CHAT_ID,text:text.slice(0,3900)})});
  const body=await response.json();
  if(!response.ok||!body.ok)return new Response('autopilot delivery unconfirmed',{status:502});
  return new Response('autopilot delivered');
}
