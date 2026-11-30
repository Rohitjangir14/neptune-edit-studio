/* Existing final-graph text review, visible beside the Type timing controls. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  window.NeptuneTypographyReading={create({state,request}){
    let serial=0,saved=null;
    function invalidate(message='Unsaved fields are not included. Save your changes or refresh before checking the saved timeline.'){
      serial++;saved=null;$('type-reading-items').replaceChildren();$('type-reading-check').disabled=true;
      $('type-reading-status').textContent=message;
    }
    async function check(){
      if(!saved)return;
      const generation=++serial,current=saved;$('type-reading-check').disabled=true;
      $('type-reading-status').textContent='Checking reading holds and bounds in the saved timeline…';
      try{
        const result=await request(`/api/captions/review?revision=${current.revision}&profile=social_review`);
        if(generation!==serial||state()!==current)return;
        if(result.revision!==current.revision||result.policy!=='final-text-review-v1'||!Array.isArray(result.items))
          throw Error('The text review changed. Refresh and check again.');
        const layers=new Map((current.canonical_timeline?.composition?.layers||[]).filter(l=>l.enabled!==false&&l.content?.typography_v1).map(l=>[l.layer_id,l]));
        const rows=result.items.filter(row=>['creative','lyric'].includes(row.kind));
        if(rows.length!==layers.size||rows.some(row=>!layers.has(row.id))||new Set(rows.map(row=>row.id)).size!==rows.length)
          throw Error('The reviewed titles do not match this saved timeline. Refresh and check again.');
        if(rows.some(row=>{const layer=layers.get(row.id);return row.text!==layer.content.typography_v1.text||row.start_us!==layer.timeline_start_us||row.end_us!==layer.timeline_end_us;}))
          throw Error('The reviewed wording or timing changed. Refresh and check again.');
        $('type-reading-items').replaceChildren();let count=0;
        for(const row of rows){
          const layer=layers.get(row.id),card=document.createElement('article'),words=document.createElement('p'),hold=document.createElement('p');
          card.dataset.readingTarget=row.id;words.textContent=row.text;words.style.whiteSpace='pre-wrap';card.append(words);
          hold.textContent=`Saved ${(row.start_us/1e6).toFixed(2)}–${(row.end_us/1e6).toFixed(2)} s · complete-message hold ${(row.settled_hold_us/1e6).toFixed(3)} s`;card.append(hold);
          for(const finding of row.issues){
            count++;const note=document.createElement('p');note.textContent=finding.message+
              (Number.isFinite(finding.required_us)?` Required hold: ${(finding.required_us/1e6).toFixed(3)} s.`:'');card.append(note);
          }
          if(!row.issues.length){const note=document.createElement('p');note.textContent='No structural timing or bounds findings in this check.';card.append(note);}
          const link=document.createElement('a');link.textContent=layer.locked?'Inspect locked title':'Edit this title';
          link.href=window.NeptuneEditorContext.href(current,{kind:'layer',id:row.id},row.start_us,'/static/typography.html');card.append(link);$('type-reading-items').append(card);
        }
        const other=result.items.filter(row=>!['creative','lyric'].includes(row.kind)).reduce((n,row)=>n+row.issues.length,0);
        $('type-reading-status').textContent=`Saved revision ${current.revision}: ${rows.length} Type titles, ${count} structural findings.`+
          (other?` ${other} other caption findings are available in Captions.`:'')+' Continuous picture/music and human readability review are still required.';
      }catch(error){if(generation===serial&&state()===current){$('type-reading-items').replaceChildren();$('type-reading-status').textContent=error.message;}}
      finally{if(generation===serial&&state()===current)$('type-reading-check').disabled=false;}
    }
    $('type-reading-check').onclick=check;
    return {bind(next){invalidate('Checking saved titles…');saved=next;return check();},invalidate,check};
  }};
})();
