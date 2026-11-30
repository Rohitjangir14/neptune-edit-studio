(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let templates = [], media = [], selected = null, busy = false, lastJobs = '';
  const el = (tag, text, cls) => { const n = document.createElement(tag); if(text !== undefined) n.textContent=text; if(cls)n.className=cls; return n; };
  const notice = message => { $('notice').textContent = message; };
  async function api(path, options) {
    const response = await fetch('/api/template-studio' + path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data));
    return data;
  }
  function buttons(){ const disabled = busy || !selected || !media.some(m=>m.checked); $('preview').disabled=disabled; $('render').disabled=disabled; }
  function gallery(){
    $('gallery').replaceChildren();
    const query = $('search').value.toLowerCase();
    templates.filter(t => (! $('category').value || t.category===$('category').value) && (t.name+' '+t.description).toLowerCase().includes(query)).forEach(t=>{
      const card=el('article',undefined,'card'+(selected===t.id?' selected':''));
      if(t.preview_url && t.preview_url.startsWith('/static/template-previews/')){
        const video=el('video'); video.src=t.preview_url; video.poster=t.preview_url.replace(/\.mp4$/,'.jpg'); video.controls=true; video.muted=true; video.loop=true; video.preload='metadata'; video.playsInline=true; card.append(video);
      } else {const blank=el('p','Use “Preview on my footage” to watch this recipe.');blank.style.padding='25px';card.append(blank);}
      const body=el('div',undefined,'body'); body.append(el('span',t.category,'tag'),el('h3',t.name),el('p',t.description));
      const choose=el('button',selected===t.id?'Selected':'Choose this template');choose.onclick=()=>{selected=t.id;$('selection').textContent=t.name;gallery();buttons();};body.append(choose);card.append(body);$('gallery').append(card);
    });
    if(!$('gallery').children.length)$('gallery').append(el('p','No matching templates.'));
  }
  async function upload(file){ const body=new FormData();body.append('file',file);return api('/media',{method:'POST',body}); }
  $('upload').onchange=async()=>{
    busy=true;buttons();
    try{for(const file of $('upload').files){notice('Importing '+file.name+'…');const m=await upload(file);media.push({...m,checked:true});}notice('Footage ready. Select a template and preview or render.');}
    catch(e){notice(e.message);}finally{busy=false;$('upload').value='';files();buttons();}
  };
  function files(){ $('files').replaceChildren(); media.forEach(m=>{const label=el('label',undefined,'file-row'),check=el('input');check.type='checkbox';check.checked=m.checked;check.onchange=()=>{m.checked=check.checked;buttons();};label.append(check,document.createTextNode(`${m.name} · ${m.duration.toFixed(1)}s · ${m.width}×${m.height}`));$('files').append(label);}); }
  async function submit(preview){busy=true;buttons();try{const ids=media.filter(m=>m.checked).map(m=>m.id);await api('/batches',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({template_id:selected,media_ids:preview?ids.slice(0,1):ids,preview})});notice(preview?'Preview queued for the first selected video.':'Selected videos queued.');await refreshJobs();}catch(e){notice(e.message);}finally{busy=false;buttons();}}
  $('preview').onclick=()=>submit(true);$('render').onclick=()=>submit(false);
  async function refreshJobs(){
    const jobs=await api('/jobs');const serial=JSON.stringify(jobs);if(serial===lastJobs)return;lastJobs=serial;$('jobs').replaceChildren();
    jobs.forEach(j=>{
      const row=el('div',undefined,'job');row.append(el('span',`${j.media_name} · ${j.template_name}${j.preview?' · preview':''}`),el('strong',String(j.status).replaceAll('_',' ')));
      if(j.message)row.append(el('p',j.message));if(j.error)row.append(el('p',j.error,'error'));
      if(['queued','running','rendering','cancel_requested'].includes(j.status)){
        const cancel=el('button',j.status==='cancel_requested'?'Cancellation requested':'Cancel');cancel.disabled=j.status==='cancel_requested';
        cancel.onclick=async()=>{cancel.disabled=true;try{await api(`/jobs/${encodeURIComponent(j.id)}/cancel`,{method:'POST'});await refreshJobs();}catch(e){notice('Cancellation could not be confirmed: '+e.message);cancel.disabled=false;}};
        row.append(cancel);
      }
      if(j.output_url&&j.status==='completed'){const link=el('a','Download');link.href=j.output_url;link.download='';row.append(link);const video=el('video');video.src=j.output_url;video.controls=true;video.preload='none';row.append(video);}
      $('jobs').append(row);
    });
    if(!jobs.length)$('jobs').append(el('p','No render jobs yet.'));
  }
  $('reference').onclick=async()=>{const file=$('referenceFile').files[0],name=$('referenceName').value.trim();if(!file||!name){notice('Add a reference video and template name first.');return;}$('reference').disabled=true;try{notice('Saving reference video…');const ref=await upload(file);const result=await api('/references',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({media_id:ref.id,name,notes:$('referenceNotes').value})});$('prompt').value=result.prompt;$('prompt').hidden=false;$('copy').hidden=false;notice('Reference saved. Copy the instruction into Antigravity to build the template.');}catch(e){notice(e.message);}finally{$('reference').disabled=false;}};
  $('copy').onclick=async()=>{try{await navigator.clipboard.writeText($('prompt').value);notice('Instruction copied.');}catch(e){$('prompt').select();notice('Select and copy the instruction above.');}};
  $('search').oninput=gallery;$('category').onchange=gallery;
  async function poll(){try{if(!document.hidden)await refreshJobs();}catch(e){notice('Could not refresh jobs: '+e.message);}finally{setTimeout(poll,3000);}}
  
  // Reference Template Library Foundation
  async function refreshReferencesAndProfiles(){
    try {
      const refs = await api('/references');
      const refSelect = $('newProfRefSelect');
      if (refSelect) {
        refSelect.replaceChildren(el('option', 'None (Standalone)'));
        refs.forEach(r => {
          const opt = el('option', `${r.name} (${r.duration.toFixed(1)}s, ${r.width}x${r.height})`);
          opt.value = r.id;
          refSelect.append(opt);
        });
      }

      const profiles = await api('/profiles');
      const listContainer = $('profileList');
      if (listContainer) {
        listContainer.replaceChildren();
        if (!profiles.length) {
          listContainer.append(el('p', 'No template profiles saved yet.', 'muted'));
        } else {
          profiles.forEach(p => {
            const card = el('div', undefined, 'card');
            card.style.padding = '14px';
            const head = el('div', undefined, 'row');
            head.append(
              el('strong', p.name),
              el('span', p.analysis_status.toUpperCase(), 'tag')
            );
            card.append(head);
            const details = el('div', undefined, 'muted');
            details.style.marginTop = '6px';
            const userPacing = p.user_specified_settings?.pacing_preference || 'balanced';
            const userPunch = p.user_specified_settings?.punch_in_intensity || 'restrained';
            const userCapY = p.user_specified_settings?.caption_position_y || 1050;
            details.textContent = `User Settings: Pacing: ${userPacing} · Punch-In: ${userPunch} · Caption Y: ${userCapY}px`;
            card.append(details);

            const noticeBox = el('div', p.application_notice || 'Adaptive application awaits Codex editing engine.', 'muted');
            noticeBox.style.marginTop = '8px';
            noticeBox.style.fontSize = '12px';
            noticeBox.style.color = '#83edcf';
            card.append(noticeBox);

            listContainer.append(card);
          });
        }
      }
    } catch(err) {
      console.warn('Could not refresh reference library:', err);
    }
  }

  const importBtn = $('refImportBtn');
  if (importBtn) {
    importBtn.onclick = async () => {
      const fileInput = $('refImportFile');
      const statusEl = $('refImportStatus');
      if (!fileInput || !fileInput.files.length) {
        if (statusEl) statusEl.textContent = 'Please choose a video file to import.';
        return;
      }
      importBtn.disabled = true;
      if (statusEl) statusEl.textContent = 'Uploading and probing reference visual metadata...';
      try {
        const formData = new FormData();
        formData.append('file', fileInput.files[0]);
        const refRecord = await api('/references/import', { method: 'POST', body: formData });
        if (statusEl) {
          statusEl.textContent = `✓ Ingested ${refRecord.name}: ${refRecord.duration.toFixed(1)}s, ${refRecord.width}×${refRecord.height} @ ${refRecord.fps.toFixed(1)}fps. Status: ${refRecord.status}.`;
        }
        fileInput.value = '';
        await refreshReferencesAndProfiles();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Error: ${err.message}`;
      } finally {
        importBtn.disabled = false;
      }
    };
  }

  const saveProfBtn = $('saveProfileBtn');
  if (saveProfBtn) {
    saveProfBtn.onclick = async () => {
      const name = ($('newProfName').value || '').trim();
      const noticeEl = $('profileSaveNotice');
      if (!name) {
        if (noticeEl) noticeEl.textContent = 'Please provide a profile name.';
        return;
      }
      saveProfBtn.disabled = true;
      try {
        const payload = {
          name: name,
          reference_media_id: $('newProfRefSelect').value || null,
          user_specified_settings: {
            pacing_preference: $('newProfPacing').value,
            punch_in_intensity: $('newProfPunchIn').value,
            caption_position_y: parseInt($('newProfCaptionY').value, 10) || 1050,
            aspect_ratio: $('newProfAspectRatio').value
          },
          required_capabilities: ['punch_in', 'subtitles_render', 'cut_and_ripple']
        };
        const res = await api('/profiles', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        if (noticeEl) {
          noticeEl.textContent = `✓ Profile '${res.name}' saved with status '${res.analysis_status}'. Adaptive application awaits Codex engine.`;
        }
        $('newProfName').value = '';
        await refreshReferencesAndProfiles();
      } catch (err) {
        if (noticeEl) noticeEl.textContent = `Error: ${err.message}`;
      } finally {
        saveProfBtn.disabled = false;
      }
    };
  }

  api('/templates').then(data=>{templates=data;[...new Set(data.map(t=>t.category))].forEach(c=>{const o=el('option',c);o.value=c;$('category').append(o);});gallery();poll();refreshReferencesAndProfiles();}).catch(e=>notice(e.message));
})();
