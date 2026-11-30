(()=>{

 const $=id=>document.getElementById(id);let state;let inspectionJobs=[];

 async function request(url,body){const r=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Neptune-Revision':String(state.revision)},body:JSON.stringify(body)});const data=await r.json();if(!r.ok)throw Error(data.error||data.message||JSON.stringify(data));return data;}

 const run=fn=>async()=>{const buttons=[...document.querySelectorAll('button')].map(b=>[b,b.disabled]);buttons.forEach(([b])=>b.disabled=true);try{await fn();}catch(e){$('status').textContent=e.message;}finally{buttons.forEach(([b,disabled])=>b.disabled=disabled);$('apply').disabled=!$('plan').value.trim();}};

 async function refresh(){state=await request('/api/project');$('plan').value='';$('apply').disabled=true;$('status').textContent=`Revision ${state.revision}. Changes remain undoable.`;$('effects').replaceChildren();for(const effect of state.canonical_timeline?.composition?.transitions||[]){const p=document.createElement('p');p.textContent=`${effect.family} · ${(effect.duration_us/1e6).toFixed(3)}s · strength ${effect.strength.toFixed(2)}`;const b=document.createElement('button');b.textContent='Remove transition';b.disabled=effect.locked;b.onclick=run(async()=>{await request('/api/edit-action/apply',{expected_revision:state.revision,action:{action_type:'REMOVE_TRANSITION',target_ids:[effect.transition_id]}});await refresh();});p.append(b);if(effect.locked){const u=document.createElement('button');u.textContent='Unlock transition';u.onclick=run(async()=>{await request('/api/edit-action/apply',{expected_revision:state.revision,action:{action_type:'UNLOCK_TRANSITION',target_ids:[effect.transition_id]}});await refresh();});p.append(u);}$('effects').append(p);}}

 $('analyze').onclick=run(async()=>{$('status').textContent='Analyzing reframed source motion and protected timing…';$('plan').value='';const r=await request('/api/motion-intelligence/plan',{expected_revision:state.revision,intent:$('intent').value});$('decisions').replaceChildren();for(const d of r.report.decisions||[]){const p=document.createElement('article');p.textContent=`${(d.cut_us/1e6).toFixed(2)}s · ${d.decision}: ${d.reason}`;$('decisions').append(p);}for(const d of r.report.temporal_decisions||[]){const p=document.createElement('article');p.textContent=`${d.decision}: ${d.reason||'Bounded temporal emphasis preserves full source coverage.'}`;$('decisions').append(p);}$('evidence').textContent=JSON.stringify(r.report,null,2);$('plan').value=r.plan?JSON.stringify(r.plan,null,2):'';$('status').textContent=r.report.reason||'Review the evidence and editable plan before applying.';});

 $('packet').onclick=run(async()=>{
  $('plan').value='';$('inspection-status').textContent='Preparing bounded visual evidence…';
  const result=await request('/api/motion-intelligence/deep-inspection/prepare',{expected_revision:state.revision});
  inspectionJobs=result.jobs||[];$('inspection-jobs').replaceChildren();
  for(const job of inspectionJobs){const p=document.createElement('p');p.textContent=`${(job.cut_us/1e6).toFixed(3)}s · ${job.frame_count} images · ${job.status}`;$('inspection-jobs').append(p);}
  $('evidence').textContent=JSON.stringify(result,null,2);
  $('inspection-status').textContent=inspectionJobs.length?'Evidence ready. Your attached agent can inspect these jobs through the semantic inspection API. Check back after it submits observations.':'No eligible boundaries need inspection.';
 });
 $('action-review').onclick=run(async()=>{
  $('plan').value='';if(!inspectionJobs.length)throw Error('Prepare inspection first.');
  const result=await request('/api/motion-intelligence/deep-inspection/plan',{expected_revision:state.revision,packet_ids:inspectionJobs.map(j=>j.packet_id)});
  $('evidence').textContent=JSON.stringify(result.report,null,2);$('decisions').replaceChildren();
  for(const d of result.report.decisions){const p=document.createElement('article');p.textContent=`${(d.cut_us/1e6).toFixed(3)}s · ${d.decision}: ${d.reason}`;for(const fact of d.semantic_reason_evidence){const line=document.createElement('p');line.textContent=fact;p.append(line);}$('decisions').append(p);}
  $('plan').value=result.plan.actions.length?JSON.stringify(result.plan,null,2):'';
  $('status').textContent=result.plan.actions.length?'Review the evidence-backed editable proposal.':'Semantic review preserves the current edit. See the boundary reasons.';
 });

 $('apply').onclick=run(async()=>{await request('/api/edit-plan/apply',{plan:JSON.parse($('plan').value)});await refresh();$('status').textContent='Applied. Inspect in the editor and undo if preferred.';});

 $('refresh').onclick=run(refresh);$('undo').onclick=run(async()=>{await request('/api/project/undo',{});await refresh();});$('redo').onclick=run(async()=>{await request('/api/project/redo',{});await refresh();});

 $('preview').onclick=()=>{$('frame').src=`/api/composition/preview-frame?time_us=${Math.round(Number($('time').value)*1e6)}&revision=${state.revision}`;};

 run(refresh)();

})();

