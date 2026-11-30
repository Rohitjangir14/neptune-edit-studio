(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  window.NeptuneCaptionPackage = {create({state,request,status}) {
    let pending=null,serial=0,timer=null,jobId=sessionStorage.getItem('neptune.caption-package-job')||sessionStorage.getItem('neptune.caption-package-last');
    function invalidate() { serial++;pending=null;$('package-proposal').hidden=true;$('package-accept').checked=false; }
    const run=fn=>async()=>{try{await fn();}catch(error){status(error.message);}};
    async function poll() {
      if(!jobId)return;const identity=jobId;
      try {
        const response=await fetch('/api/jobs/'+encodeURIComponent(identity));
        if(response.status===404){jobId=null;for(const key of ['neptune.caption-package-job','neptune.caption-package-last'])if(sessionStorage.getItem(key)===identity)sessionStorage.removeItem(key);$('package-status').textContent='Saved delivery job is unavailable; no completion was confirmed.';$('package-review').disabled=false;return;}
        if(!response.ok)throw Error('Delivery tracking unavailable');
        const result=await response.json(),job=result.job||result;if(identity!==jobId)return;
        if(job.job_type!=='caption_delivery')throw Error('Saved identity is not a caption delivery job');
        $('package-status').textContent=`Saved revision ${job.project_revision} · ${job.message||job.status} · ${Math.round(job.progress||0)}%`;
        const terminal=['completed','failed','cancelled','interrupted'].includes(job.status)&&!job.worker_active;
        if(job.status==='completed'&&job.output_file){
          const path=job.output_file.replace(/\\/g,'/');
          if(!/^output_videos\/[^/]+\.zip$/.test(path)||path.includes('..'))throw Error('Invalid delivery download path');
          $('package-download').href='/'+path;$('package-download').hidden=false;
          sessionStorage.setItem('neptune.caption-package-last',identity);
        }
        $('package-cancel').hidden=terminal;
        if(terminal){jobId=null;sessionStorage.removeItem('neptune.caption-package-job');$('package-review').disabled=false;}
        else timer=setTimeout(poll,1200);
      }catch(error){$('package-status').textContent=error.message+'; the saved job has not been confirmed stopped.';timer=setTimeout(poll,3000);}
    }
    $('package-review').onclick=run(async()=>{
      if(jobId)throw Error('Wait for the current delivery owner to finish.');
      invalidate();const generation=serial,current=state();if(!current)throw Error('Refresh the project first.');
      const body={expected_revision:current.revision,track_id:$('track').value||null,profile:$('profile').value};
      $('package-review').disabled=true;
      try {
        const result=await request('/api/captions/delivery/plan',body);
        if(generation!==serial||state()?.revision!==body.expected_revision)return;
        pending={...body,reviewed_plan_sha256:result.review.review_sha256};
        const findings=result.review.findings;
        $('package-summary').textContent=`Saved revision ${current.revision} · Video without caption burn-in + SRT + VTT + manifest\nCreative Type and brand headings remain.\n`+
          (findings.length?findings.map(f=>`Cue ${f.cue}: ${f.message}${f.actual_us!==undefined?' ('+(f.actual_us/1e6).toFixed(3)+' s)':''}`).join('\n'):'No findings in the checked delivery rules; this is not certification.');
        $('package-accept-label').hidden=!findings.length;$('package-export').disabled=!!findings.length;
        $('package-proposal').hidden=false;
      }finally{$('package-review').disabled=!!jobId;}
    });
    $('package-accept').onchange=()=>{$('package-export').disabled=!pending||(!$('package-accept-label').hidden&&!$('package-accept').checked);};
    $('package-discard').onclick=invalidate;
    $('package-export').onclick=run(async()=>{
      if(!pending||pending.expected_revision!==state()?.revision)throw Error('Review the saved delivery again.');
      if(!$('package-accept-label').hidden&&!$('package-accept').checked)throw Error('Review the listed findings first.');
      $('package-export').disabled=true;
      try {
        const result=await request('/api/captions/delivery/export',{...pending,accept_findings:$('package-accept').checked});
        jobId=result.job_id;sessionStorage.setItem('neptune.caption-package-job',jobId);invalidate();
        $('package-download').hidden=true;$('package-review').disabled=true;$('package-cancel').hidden=false;await poll();
      }finally{$('package-export').disabled=false;}
    });
    $('package-cancel').onclick=run(async()=>{if(jobId){await request('/api/jobs/'+encodeURIComponent(jobId)+'/cancel',{});$('package-status').textContent='Cancellation requested; waiting for the execution owner.';}});
    $('caption-design-controls').addEventListener('input',invalidate);
    $('new-sound-editor').addEventListener('input',invalidate);
    window.addEventListener('beforeunload',()=>clearTimeout(timer));
    if(jobId){$('package-review').disabled=true;poll();}
    return {invalidate,bind:invalidate};
  }};
})();
