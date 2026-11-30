document.addEventListener('DOMContentLoaded', () => {
  const q=s=>document.querySelector(s), by=id=>document.getElementById(id);
  const make=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  // Reparent existing controls: their IDs, values and event listeners stay intact.
  const header=q('.app-master-header'); header.append(q('.ai-director-cluster'));
  const workspace=q('.studio-main-workspace'),library=make('aside',undefined,'studio-library');library.setAttribute('aria-label','Media and template library');
  const title=make('div',undefined,'panel-titlebar');title.append(make('span','Project library'));const importButton=make('button','+ Import');importButton.onclick=()=>by('mediaFileInput').click();title.append(importButton);library.append(title);
  const tabs=make('div',undefined,'library-tabs');tabs.setAttribute('role','tablist');tabs.setAttribute('aria-label','Library views');library.append(tabs);
  const panes={};let templateItems=[];
  for(const [id,label] of [['templates','Templates'],['media','Media'],['transcript','Transcript']]){
    const button=make('button',label);button.id='library-tab-'+id;button.setAttribute('role','tab');button.setAttribute('aria-controls','library-pane-'+id);button.setAttribute('aria-selected',String(id==='templates'));tabs.append(button);
    const pane=make('section',undefined,'library-pane');pane.id='library-pane-'+id;pane.setAttribute('role','tabpanel');pane.setAttribute('aria-labelledby',button.id);pane.hidden=id!=='templates';library.append(pane);panes[id]=pane;
    button.onclick=()=>{for(const [key,p] of Object.entries(panes)){p.hidden=key!==id;by('library-tab-'+key).setAttribute('aria-selected',String(key===id));}};
  }
  workspace.prepend(library);
  const search=make('input',undefined,'library-search');search.placeholder='Find an edit style';search.setAttribute('aria-label','Find an edit style');panes.templates.append(search,make('p','Choose a look, preview it on your footage, then edit a whole batch.','library-hint'));
  const cards=make('div');panes.templates.append(cards);const browse=make('a','Open Template Studio ↗','library-open-link');browse.href='/static/template-studio.html';panes.templates.append(browse);
  function drawTemplates(){cards.replaceChildren();const matches=templateItems.filter(t=>(t.name+' '+t.category).toLowerCase().includes(search.value.toLowerCase()));matches.forEach(t=>{const card=make('a',undefined,'library-template');card.href='/static/template-studio.html';card.setAttribute('aria-label','Browse '+t.name);if(t.preview_url?.startsWith('/static/template-previews/')){const img=make('img');img.src=t.preview_url.replace(/\.mp4$/,'.jpg');img.alt='';card.append(img);}const body=make('div');body.append(make('strong',t.name),make('small',t.category),make('small','Preview & use →'));card.append(body);cards.append(card);});if(!matches.length)cards.append(make('p','No matching styles.','library-hint'));}
  search.oninput=drawTemplates;fetch('/api/template-studio/templates').then(r=>{if(!r.ok)throw Error('Templates unavailable');return r.json();}).then(data=>{templateItems=data;drawTemplates();}).catch(()=>cards.append(make('p','Open Template Studio to check your template library.','library-hint')));
  const source=make('div',undefined,'library-media-card');source.append(make('strong','Current source'));const sourceName=make('p','Loading source…');source.append(sourceName);const sourceMeta=make('p');source.append(sourceMeta);panes.media.append(source,make('p','Import replaces the source in this editor. Use Template Studio to process several videos separately.','library-hint'));
  const transcript=by('transcriptList');const phraseHeading=transcript.previousElementSibling;panes.transcript.append(phraseHeading);const transcriptSearch=make('input',undefined,'library-search');transcriptSearch.placeholder='Search spoken words';transcriptSearch.setAttribute('aria-label','Search transcript');panes.transcript.append(transcriptSearch,transcript);function filterTranscript(){const term=transcriptSearch.value.toLowerCase();for(const card of transcript.children)card.hidden=!(card.querySelector('input')?.value||'').toLowerCase().includes(term);}transcriptSearch.oninput=filterTranscript;new MutationObserver(filterTranscript).observe(transcript,{childList:true});
  const inspectorTitle=make('div','Inspector','panel-titlebar');q('.inspector-sidebar').prepend(inspectorTitle);
  const captionPane=by('stepView1'),generation=captionPane.querySelector('.elevated-module-card');
  if(generation){const disclosure=make('details',undefined,'caption-generation');disclosure.append(make('summary','Generate captions'));generation.before(disclosure);disclosure.append(generation);captionPane.querySelector('h2').textContent='Captions';captionPane.querySelector('.pane-title-group p').textContent='Style, position and transcription';}
  const viewerTitle=make('div',undefined,'panel-titlebar');viewerTitle.append(make('span','Program preview'));const focus=make('button','Focus viewer');focus.setAttribute('aria-pressed','false');focus.onclick=()=>{const active=document.body.classList.toggle('studio-viewer-focus');focus.textContent=active?'Restore panels':'Focus viewer';focus.setAttribute('aria-pressed',String(active));};viewerTitle.append(focus);q('.viewport-stage-section').prepend(viewerTitle);
  // Replace static hardware claims with information the page can actually observe.
  const status=q('.studio-bottom-status-bar');
  const statusLeft=make('div',undefined,'status-bar-left'),statusRight=make('div','Space · Play / pause     Ctrl+S · Save','status-bar-right');
  statusLeft.append(make('span','Shared composition'));
  for (const id of ['studioCanvasLabel','studioFpsLabel','studioDurationLabel']) {
    const label=by(id); if(label) statusLeft.append(label);
  }
  status.replaceChildren(statusLeft,statusRight);
  const video=by('baseVideoPlayer');function mediaInfo(){const name=by('sourceVideoName')?.textContent||'Current video';sourceName.textContent=name;const info=video.videoWidth?`${video.videoWidth} × ${video.videoHeight} · ${Number.isFinite(video.duration)?video.duration.toFixed(1)+' sec':''}`:'Video metadata not available';sourceMeta.textContent=info;}
  video.addEventListener('loadedmetadata',mediaInfo);video.addEventListener('error',()=>{sourceMeta.textContent='Source unavailable. Import a video to continue.';});mediaInfo();const originalSource=by('sourceVideoName');if(originalSource)new MutationObserver(mediaInfo).observe(originalSource,{childList:true,subtree:true,characterData:true});
  q('.timeline-fps-badge').textContent='';
});
