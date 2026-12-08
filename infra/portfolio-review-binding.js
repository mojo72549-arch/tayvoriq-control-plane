// A recalled stock review has its own immutable binding, independent of production.
export function portfolioReviewPointer(inventory,binding){
  if(inventory?.schema!=='tayvoriq-ready-portfolio-v1'||!Array.isArray(inventory.videos)
    ||binding?.schema!=='tayvoriq-artifact-approval'||binding.state!=='PENDING'
    ||binding.portfolio_hold?.state!=='RESUMED')return null;
  const row=inventory.videos.find(v=>String(v.run_id)===String(binding.review_id)&&v.request_id===binding.request_id);
  const pointer=row?.pointer;
  if(row?.status!=='AWAITING_TELEGRAM'||row.publish_allowed!==false||!row.recall_key
    ||!/^[a-f0-9]{64}$/.test(row.source_context_sha256||'')||row.source_context_sha256!==binding.source_context_sha256
    ||pointer?.schema!=='tayvoriq-active-production-request-v1'||pointer.state!=='COMPLETED'
    ||pointer.request_id!==row.request_id||String(pointer.golden_path_run_id)!==String(row.run_id)
    ||pointer.source_context_sha256!==row.source_context_sha256
    ||!['index.html','short_youtube.mp4','short_tiktok.mp4'].every(name=>
      /^[a-f0-9]{64}$/.test(row.files_sha256?.[name]||'')&&row.files_sha256[name]===binding.files_sha256?.[name]))return null;
  return {...pointer,allow_publish:false};
}
