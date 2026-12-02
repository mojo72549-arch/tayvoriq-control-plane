// A display projection, not an authorization or quality decision.
const roles={source_analyst:'Quellenagent',story_editor:'Story-Agent',visual_director:'Bild- und Tonregie',critical_reviewer:'Kritischer Prüfer'};
const order=Object.keys(roles);
export function projectCouncil(request,owner){
  const report=request?.editorial_council;
  if(!request?.request_id||request.request_id!==owner?.request_id||
      request.golden_path_run_id!==(owner.golden_path_run_id??owner.run_id)||
      !/^[a-f0-9]{64}$/.test(request.source_context_sha256||'')||
      request.source_context_sha256!==owner.source_context_sha256||
      report?.schema!=='tayvoriq-editorial-council-v1'||
      report.selection_id!==request.selection_id||
      report.source_context_sha256!==request.source_context_sha256||
      report.advisory_only!==true||report.quality_verified!==false||report.can_publish!==false||
      report.quality_gates_weakened!==false||report.independent_model_verification!==false||
      !['ADVISORY_COMPLETE','PARTIAL','UNAVAILABLE','SKIPPED_BUDGET'].includes(report.status)||
      !Array.isArray(report.messages)||report.messages.length>order.length||
      (report.status==='ADVISORY_COMPLETE'&&report.messages.length!==order.length))return null;
  let previous=null;
  for(const [index,m] of report.messages.entries()){
    if(m.role!==order[index]||m.parent_message_sha256!==previous||
        !/^[a-f0-9]{64}$/.test(m.message_sha256||'')||
        m.input_evidence_sha256!==report.evidence_sha256||
        !['PROPOSAL','CONCERN','INSUFFICIENT_EVIDENCE'].includes(m.verdict)||
        typeof m.recommendation!=='string'||typeof m.model!=='string')return null;
    previous=m.message_sha256;
  }
  return {status:report.status,topic:String(request.topic||report.topic||'').slice(0,200),
    advisory_only:true,reference_review_id:report.reference_review_id,
    messages:report.messages.map(m=>({role:m.role,label:roles[m.role],model:m.model.slice(0,80),
      verdict:m.verdict,recommendation:m.recommendation.slice(0,700),
      source_ids:Array.isArray(m.source_ids)?m.source_ids.slice(0,8):[],
      open_issues:Array.isArray(m.open_issues)?m.open_issues.filter(x=>typeof x==='string').slice(0,4):[]}))};
}
