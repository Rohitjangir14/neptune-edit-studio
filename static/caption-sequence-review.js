(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const make = (tag, text) => {const node=document.createElement(tag);if(text!==undefined)node.textContent=text;return node;};
  window.NeptuneCaptionSequenceReview = {create({state,request,onApplied,onPreview,status}) {
    let serial=0,evidence=null,rows=[],pending=null,image=null,applying=false;
    const run=fn=>async()=>{try{await fn();}catch(error){status(error.message);}};
    function invalidate(){serial++;pending=null;$('sequence-review-proposal').hidden=true;$('sequence-review-frame').hidden=true;if(image)URL.revokeObjectURL(image);image=null;}
    function discard(){invalidate();evidence=null;rows=[];$('sequence-review-sections').replaceChildren();}
    function brief(){return {purpose:$('sequence-review-purpose').value,instructions:$('sequence-review-instructions').value,
      audience:$('sequence-review-audience').value,platform:$('sequence-review-platform').value,language:$('sequence-review-language').value,
      accessible_rendition:$('sequence-review-accessible').checked,preferred_mode:$('sequence-review-mode').value||null};}
    function field(parent,labelText,value,tag='input'){
      const label=make('label',labelText+' '),input=make(tag);input.value=value;label.append(input);parent.append(label);return input;
    }
    function select(parent,labelText,options,value){const input=field(parent,labelText,value,'select');for(const [key,label] of options){const option=make('option',label);option.value=key;input.append(option);}input.value=value;return input;}
    function checkbox(parent,labelText,checked=false){const input=field(parent,labelText,'');input.type='checkbox';input.checked=checked;return input;}
    function savedHandoffs(current){
      $('sequence-review-handoffs').replaceChildren();
      const record=current?.canonical_timeline?.project_settings?.caption_sequence_review_v1;
      $('sequence-review-saved').textContent=record?`Saved decisions reviewed at revision ${record.reviewed_revision}. Prepare the sequence to check whether they still match this edit.`:'No saved sequence review.';
      if(!record)return;
      for(const choice of record.decisions.filter(d=>['creative_type','captions_and_type'].includes(d.treatment))){
        const card=make('article'),copy=make('p',choice.approved_copy),button=make('button','Prepare creative Type review');button.type='button';
        card.append(copy,make('p','This prepares moving-frame evidence in the existing Type workflow. Creative text still needs design review.'),button);
        button.onclick=run(async()=>{
          const generation=serial,revision=state()?.revision;button.disabled=true;
          try{const result=await request('/api/captions/sequence-review/type-evidence',{expected_revision:revision,section_id:choice.section_id});
            if(generation!==serial||state()?.revision!==revision)return;
            if(!/^\/static\/typography\.html\?job_id=[a-f0-9]{64}$/.test(result.url))throw Error('Invalid Type review link');
            const link=make('a','Open the prepared Type review');link.href=result.url;card.append(link);
          }finally{button.disabled=false;}
        });$('sequence-review-handoffs').append(card);
      }
    }
    function sectionCard(section,saved){
      const card=make('article'),start=(section.start_us/1e6).toFixed(2),end=(section.end_us/1e6).toFixed(2);
      card.append(make('h3',`${start}–${end} s`));
      for(const reason of section.reasons)card.append(make('p',reason));
      if(section.speech.length)card.append(make('p','Existing speech: '+section.speech.map(i=>i.text).join(' / ')));
      if(section.sounds.length)card.append(make('p','Reviewed sounds: '+section.sounds.map(i=>i.text).join(' / ')));
      if(section.creative_layers.length)card.append(make('p','Existing creative text: '+section.creative_layers.map(i=>i.text).join(' / ')));
      const watch=make('button','Preview this section');watch.type='button';watch.onclick=run(()=>onPreview(section.start_us));card.append(watch);
      const treatment=select(card,'Treatment', [['needs_review','Needs review'],['captions','Faithful captions'],['creative_type','Creative Type after review'],['captions_and_type','Captions and creative Type'],['no_new_text','Keep existing text; add nothing']],saved?.treatment||'needs_review');
      const audio=select(card,'Audio check',[['not_reviewed','Not reviewed'],['speech_verified','I reviewed the speech/audio'],['no_dialogue_verified','I confirmed no dialogue']],saved?.audio_review||'not_reviewed');
      const picture=checkbox(card,'I reviewed the picture and composition',saved?.picture_reviewed||false);
      const rationale=field(card,'Why this treatment?',saved?.rationale||'','textarea');rationale.maxLength=800;
      const modes=[['','Preserve existing caption design'],['clean_professional','Clean Professional'],['expressive_creator','Expressive Creator'],['cinematic_minimal','Cinematic Minimal']];
      card.append(make('p','Suggested style: '+section.suggested_mode.replaceAll('_',' ')+'. This follows customer intent or saved project style; it is not an emotion prediction.'));
      const mode=select(card,'Caption design',modes,saved?.caption_mode||'');
      const emphasis=[];
      for(const caption of section.speech){
        const words=[['','No new emphasis'],...caption.words.map((word,index)=>[String(index),word.word])];
        const input=select(card,'Emphasize one reviewed word: '+caption.text,words,saved?.emphasis?.[caption.id]===undefined?'':String(saved.emphasis[caption.id]));
        input.disabled=mode.value!=='expressive_creator';emphasis.push({id:caption.id,input});
      }
      mode.onchange=()=>{for(const row of emphasis){row.input.disabled=mode.value!=='expressive_creator';if(row.input.disabled)row.input.value='';}invalidate();};
      const copy=field(card,'Customer-approved creative wording',saved?.approved_copy||'','textarea');copy.maxLength=400;
      const confirmed=checkbox(card,'I approve these exact creative words and factual claims',saved?.copy_confirmed||false);
      copy.addEventListener('input',()=>{confirmed.checked=false;});
      const regionBox=make('details');regionBox.append(make('summary','Protect a face, product, sign or other picture region'));
      regionBox.append(make('p','Coordinates are fractions of the full frame. Review these regions throughout the whole section.'));
      const kind=select(regionBox,'Region',[['face','Face'],['subject','Product or subject'],['source_text','Sign or source text'],['payoff','Important reveal']], 'subject');
      const coordinates={};for(const [key,value] of Object.entries({x:.1,y:.2,width:.8,height:.4})){const input=field(regionBox,key,value);input.type='number';input.min='0';input.max='1';input.step='.01';coordinates[key]=input;}
      const regions=structuredClone(saved?.regions||[]),list=make('div');
      function drawRegions(){list.replaceChildren();regions.forEach((region,index)=>{const row=make('p',region.kind+' '+Object.entries(region.box).map(([k,v])=>`${k}: ${v}`).join(', '));const remove=make('button','Remove region');remove.type='button';remove.onclick=()=>{regions.splice(index,1);drawRegions();invalidate();};row.append(remove);list.append(row);});}
      const add=make('button','Add reviewed region');add.type='button';add.onclick=run(async()=>{if(regions.length>=12)throw Error('Review at most 12 regions per section');const box=Object.fromEntries(Object.entries(coordinates).map(([k,input])=>[k,Number(input.value)]));if(Object.values(box).some(v=>!Number.isFinite(v))||box.x<0||box.y<0||box.width<=0||box.height<=0||box.x+box.width>1||box.y+box.height>1)throw Error('Choose a region inside the full frame');regions.push({kind:kind.value,box});drawRegions();invalidate();});
      regionBox.append(add,list);drawRegions();card.append(regionBox);card.addEventListener('input',invalidate);
      $('sequence-review-sections').append(card);
      return ()=>({section_id:section.section_id,treatment:treatment.value,rationale:rationale.value,
        audio_review:audio.value,picture_reviewed:picture.checked,caption_mode:mode.value||null,
        emphasis:Object.fromEntries(emphasis.filter(r=>r.input.value!=='').map(r=>[r.id,Number(r.input.value)])),
        approved_copy:copy.value,copy_confirmed:confirmed.checked,regions:structuredClone(regions)});
    }
    $('sequence-review-prepare').onclick=run(async()=>{
      discard();const generation=serial,current=state();if(!current)throw Error('Refresh the project first');
      const body={expected_revision:current.revision,brief:brief()};$('sequence-review-prepare').disabled=true;
      try{const result=await request('/api/captions/sequence-review/prepare',body);if(generation!==serial||state()?.revision!==current.revision)return;
        evidence={...body,evidence_sha256:result.evidence_sha256};
        const saved=result.saved_review_status==='current'?result.saved_review?.decisions||[]:[];
        rows=result.sections.map(section=>sectionCard(section,saved.find(d=>d.section_id===section.section_id)));
        $('sequence-review-saved').textContent=`${result.sections.length} sections · saved review: ${result.saved_review_status}. Missing captions do not establish silence.`;
      }finally{$('sequence-review-prepare').disabled=false;}
    });
    $('sequence-review-plan').onclick=run(async()=>{
      invalidate();if(!evidence||evidence.expected_revision!==state()?.revision)throw Error('Prepare the current sequence first');
      const generation=serial,body={...evidence,decisions:rows.map(read=>read())};
      const result=await request('/api/captions/sequence-review/plan',body);if(generation!==serial||state()?.revision!==body.expected_revision)return;
      pending={body,hash:result.reviewed_plan_sha256};
      $('sequence-review-summary').textContent=`${result.plan.actions.length-1} caption design changes; existing words, timings and creative text preserved.\n`+
        `${result.type_handoffs.length} creative decisions still need the existing Type design review.\n`+
        result.warnings.map(w=>w.message).join('\n')+(result.skipped_ids.length?'\nLocked or disabled captions preserved: '+result.skipped_ids.join(', '):'')+
        `\nFinal text checks: ${result.text_review.issues.length} findings; review the caption workspace before delivery.`;
      $('sequence-review-proposal').hidden=false;
    });
    $('sequence-review-discard').onclick=invalidate;
    $('sequence-review-apply').onclick=run(async()=>{
      if(applying)return;if(!pending||pending.body.expected_revision!==state()?.revision)throw Error('Review the current sequence plan first');
      applying=true;$('sequence-review-apply').disabled=true;
      try{await request('/api/captions/sequence-review/apply',{...pending.body,reviewed_plan_sha256:pending.hash});invalidate();await onApplied();status('Saved sequence decisions through project history. Creative Type remains subject to its separate review.');}
      finally{applying=false;$('sequence-review-apply').disabled=false;}
    });
    $('sequence-review-preview').onclick=run(async()=>{
      if(!pending)throw Error('Review a sequence plan first');const generation=serial,body=pending.body,time=Number($('time').value);
      if(!Number.isFinite(time)||time<0)throw Error('Choose a valid output preview time');
      const response=await fetch('/api/captions/sequence-review/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,time_us:Math.round(time*1e6)})});
      if(!response.ok){const error=await response.json();throw Error(error.error||'Native proposal preview failed');}
      const blob=await response.blob();if(generation!==serial||state()?.revision!==body.expected_revision)return;
      if(image)URL.revokeObjectURL(image);image=URL.createObjectURL(blob);$('sequence-review-frame').src=image;$('sequence-review-frame').hidden=false;
    });
    $('sequence-review-brief').addEventListener('input',discard);
    return {invalidate,bind(current){discard();const saved=current?.canonical_timeline?.project_settings?.caption_sequence_review_v1;
      if(saved){for(const key of ['purpose','instructions','audience','platform','language'])$('sequence-review-'+key).value=saved.brief[key];$('sequence-review-mode').value=saved.brief.preferred_mode||'';$('sequence-review-accessible').checked=saved.brief.accessible_rendition;}
      savedHandoffs(current);
    }};
  }};
})();
