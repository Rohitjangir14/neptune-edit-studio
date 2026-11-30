(()=>{'use strict';
const $=id=>document.getElementById(id);let catalogue,selected;
const element=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
const footage=window.NeptuneLibraryFootage?.create(()=>{if(!catalogue)return;scope();const row=catalogue.templates.find(r=>r.id===selected);if(row)inspect(row);else render();});
function exampleUrl(row,bypass=false){const source=footage?.sample();if(!source)return '/api/color-vnext/template-library/'+encodeURIComponent(row.id)+'/example'+(bypass?'?bypass=true':'');const query=new URLSearchParams({...source,library_sha:catalogue.fingerprint,bypass});return '/api/color-vnext/template-library/'+encodeURIComponent(row.id)+'/source-example?'+query;}
function scope(){const source=footage?.sample();$('scope').textContent=source?'Actual source frame comparison. Text uses demonstration words and a sampled pose; inspect fit, subjects and the complete native motion before applying.':$('kind').value==='colour'?'Colour thumbnails use an authored signal chart. Choose source footage above, or open the colour editor for native candidate review.':'Native Type examples use a neutral reference background. Apply to approved creative text in the Type workspace; speech and music timing are not inferred.';}
function palette(node,colors){node.replaceChildren();for(const color of colors){const swatch=element('i');if(/^#[a-f0-9]{6}$/i.test(color))swatch.style.background=color;node.append(swatch);}}
function render(){
 const query=$('search').value.trim().toLowerCase(),family=$('family').value,mood=$('mood').value,kind=$('kind').value;
 const rows=catalogue.templates.filter(row=>row.kind===kind&&(!family||row.family===family)&&(!mood||row.moods.includes(mood))&&(!query||[row.name,row.family,row.use_when,...row.moods].join(' ').toLowerCase().includes(query)));
 $('cards').replaceChildren();
 for(const row of rows){const card=element('button');card.type='button';card.className='card';card.dataset.kind=row.kind;card.setAttribute('aria-pressed',String(selected===row.id));card.setAttribute('aria-label','Inspect '+row.name);
  const img=element('img');img.loading='lazy';img.alt=row.name+' · native reference example';img.src=exampleUrl(row);img.onerror=()=>{if(footage?.sample())$('status').textContent='Source comparisons unavailable. Inspect the current source again and review its SDR interpretation; no edit has been applied.';};
  const colors=element('div');colors.className='palette';palette(colors,row.palette);card.append(img,colors,element('p',row.family.toUpperCase()),element('h2',row.name),element('p',row.moods.join(' · ')));card.onclick=()=>inspect(row);$('cards').append(card);
 }
 $('status').textContent=`${rows.length} ${kind==='colour'?'colour looks':'templates'} · ${new Set(rows.map(r=>r.family)).size} families · editable native recipes`;
 if(!rows.length)$('cards').append(element('p','No matching templates. Try a broader search or another family.'));
}
function filters(){
 scope();
 for(const [id,key] of [['family','family'],['mood','moods']]){const select=$(id),old=select.value;select.replaceChildren(element('option',id==='family'?'Every family':'Every mood'));select.firstChild.value='';
  for(const value of [...new Set(catalogue.templates.filter(r=>r.kind===$('kind').value).flatMap(r=>Array.isArray(r[key])?r[key]:[r[key]]))].sort()){const o=element('option',value);o.value=value;select.append(o);}if([...select.options].some(o=>o.value===old))select.value=old;
 }render();
}
function inspect(row){selected=row.id;$('detail').hidden=false;document.querySelector('.layout').classList.add('has-detail');$('detail-family').textContent=row.family.toUpperCase();$('detail-title').textContent=row.name;
 $('example-video').pause();$('example-video').removeAttribute('src');$('example-video').hidden=row.kind==='colour';
 if(row.kind!=='colour')$('example-video').src='/api/color-vnext/template-library/'+encodeURIComponent(row.id)+'/movie';
 $('before').src=exampleUrl(row,true);$('after').src=exampleUrl(row);
 $('detail-use').textContent=row.use_when;$('detail-avoid').textContent=row.avoid_when;palette($('detail-palette'),row.palette);$('detail-rules').replaceChildren(...row.adaptation_rules.map(t=>element('li',t)));
 $('detail-sources').replaceChildren();for(const id of row.sources){const source=catalogue.sources.find(s=>s.id===id);if(!source)continue;const ref=element('div');ref.className='reference';const link=element('a',source.title);if(source.url.startsWith('https://'))link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';ref.append(link,element('small',source.kind.replaceAll('_',' ')+' · checked '+source.checked_on),element('p',source.finding));$('detail-sources').append(ref);}
 $('detail-evidence').textContent=row.evidence_level.replaceAll('_',' ')+'. The recipe is Neptune-authored; this is not an exact movie/stock match or a sales-performance claim.';
 $('comparison').querySelector('figcaption').textContent=footage?.sample()?'Original source frame':row.kind==='colour'?'Original reference chart':'Neutral reference background';
 $('use-template').href=row.kind==='colour'?'/static/sequence-color.html?look_template='+encodeURIComponent(row.id):'/static/typography.html?creative_template='+encodeURIComponent(row.id);$('use-template').textContent=row.kind==='colour'?'Use in colour editor':'Use on approved Type';render();
 if(matchMedia('(max-width:1000px)').matches)$('detail').scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'});
}
$('close-detail').onclick=()=>{selected=null;$('example-video').pause();$('detail').hidden=true;document.querySelector('.layout').classList.remove('has-detail');render();};
$('search').oninput=render;$('family').onchange=$('mood').onchange=render;$('kind').onchange=filters;
(async()=>{try{const response=await fetch('/api/color-vnext/template-library',{cache:'no-store'});if(!response.ok)throw Error('Library could not be loaded.');catalogue=await response.json();if(catalogue.version!=='neptune-creative-template-library-1')throw Error('Unsupported library version.');
 for(const recipe of catalogue.sequences||[]){const article=element('article');article.append(element('h3',recipe.name),element('p',recipe.duration_us/1e6+' seconds · '+recipe.slots.length+' source slots'),element('p',recipe.use_when));const link=element('a','Build and review this edit');link.href='/static/sequence-templates.html?recipe_id='+encodeURIComponent(recipe.id);article.append(link);$('sequences').append(article);}
 for(const kit of catalogue.kits||[]){const section=element('section');section.append(element('h3',kit.name),element('p',kit.use_when),element('p',kit.direction));for(const key of ['colour','caption','motion']){const row=catalogue.templates.find(r=>r.id===kit[key]);const link=element('a',row.name);link.href='/static/creative-library.html?template='+encodeURIComponent(row.id);section.append(link,document.createTextNode(' · '));}const rules=element('ul');rules.append(...kit.compatibility.map(t=>element('li',t)));section.append(rules);$('kits').append(section);}
 $('limits').replaceChildren(...catalogue.limits.map(t=>element('li',t)));$('version').textContent=`${catalogue.version} · Research checked ${catalogue.checked_on} · ${catalogue.fingerprint}`;filters();
 const query=new URLSearchParams(location.search),kind=query.get('kind'),id=query.get('template');if(['colour','caption','motion'].includes(kind)){$('kind').value=kind;filters();}if(id){const row=catalogue.templates.find(r=>r.id===id);if(row){$('kind').value=row.kind;filters();inspect(row);}}
 }catch(error){$('status').textContent=error.message;}})();
})();
