/* Display scopes calculated from the exact native preview supplied by Neptune. */
(() => {
  'use strict';
  function mount(parent) {
    const doc=parent.ownerDocument,el=(tag,text)=>{const n=doc.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
    const root=el('section');root.className='neptune-color-scopes';parent.append(root);
    const status=el('p','Enable scopes and request a graded or bypass preview.');status.setAttribute('role','status');
    const detail=el('p'),stats=el('p'),grid=el('div');grid.className='scope-grid';root.append(status,detail,stats,grid);
    const panels={};let generation=0;
    for(const [key,label] of [['waveform','Y′ waveform'],['parade','RGB parade'],['vectorscope','Cb / Cr vectorscope']]){
      const figure=el('figure'),canvas=el('canvas');canvas.width=key==='vectorscope'?360:600;canvas.height=330;
      canvas.setAttribute('role','img');canvas.setAttribute('aria-label',label);figure.append(el('figcaption',label),canvas);grid.append(figure);panels[key]=canvas;
    }
    function clear(message='Scopes cleared. Request a current preview.') {
      generation++;status.textContent=message;detail.textContent=stats.textContent='';
      root.dataset.ready='false';
      for(const canvas of Object.values(panels)){const c=canvas.getContext('2d');c.clearRect(0,0,canvas.width,canvas.height);}
    }
    function image(data) {
      if(typeof data!=='string'||!data.startsWith('data:image/png;base64,'))return Promise.reject(Error('Invalid native scope image.'));
      return new Promise((resolve,reject)=>{const img=new Image();img.onload=()=>resolve(img);img.onerror=()=>reject(Error('Could not decode native scope image.'));img.src=data;});
    }
    function draw(canvas,img,key,targets) {
      const c=canvas.getContext('2d'),left=45,top=26,w=canvas.width-65,h=256;
      c.clearRect(0,0,canvas.width,canvas.height);c.fillStyle='#101722';c.fillRect(0,0,canvas.width,canvas.height);
      c.drawImage(img,left,top,w,h);c.font='12px system-ui';c.fillStyle='#d8e4ef';c.strokeStyle='#506176';c.lineWidth=1;
      if(key==='vectorscope'){
        for(const f of [0,.25,.5,.75,1]){
          c.beginPath();c.moveTo(left+f*w,top);c.lineTo(left+f*w,top+h);c.moveTo(left,top+f*h);c.lineTo(left+w,top+f*h);c.stroke();
          c.fillText((.5-f).toFixed(2),2,top+f*h+4);
        }
        c.fillText('Cb −0.5',left,top+h+20);c.fillText('+0.5',left+w-30,top+h+20);c.fillText('Cr ↑',4,14);
        for(const target of targets){const x=left+(target.cb+.5)*w,y=top+(.5-target.cr)*h;c.strokeRect(x-4,y-4,8,8);c.fillText(target.label,Math.min(left+w-10,Math.max(left,x+6)),Math.max(12,y-5));}
      }else{
        for(const f of [0,.25,.5,.75,1]){const y=top+(1-f)*h;c.beginPath();c.moveTo(left,y);c.lineTo(left+w,y);c.stroke();c.fillText(`${Math.round(f*100)}%`,2,y+4);}
        if(key==='parade')for(let i=0;i<3;i++){
          if(i){c.beginPath();c.moveTo(left+i*w/3,top);c.lineTo(left+i*w/3,top+h);c.stroke();}
          c.fillStyle=['#ff9797','#94e79e','#a0baff'][i];c.fillText(['R′','G′','B′'][i],left+(i+.5)*w/3-5,16);
        }
        c.fillStyle='#d8e4ef';c.fillText('Image position →',left+w/2-45,top+h+23);
      }
    }
    async function show(packet) {
      const id=++generation;
      if(packet?.version!=='preview-rgb8-scopes-1'||packet.signal?.bit_depth!==8||!packet.frame||!packet.statistics)throw Error('Unsupported native scope packet.');
      const loaded=await Promise.all(['waveform','parade','vectorscope'].map(key=>image(packet.plots?.[key])));
      if(id!==generation)return false;
      const targets=packet.vector_targets_100_percent_rgb||[];
      ['waveform','parade','vectorscope'].forEach((key,i)=>draw(panels[key],loaded[i],key,targets));
      const frame=packet.frame,s=packet.statistics,mode=frame.bypass_color?'colour bypass':'graded';
      status.textContent=`Revision ${frame.revision} · ${(frame.output_time_us/1e6).toFixed(6)}s · ${mode} · ${s.width}×${s.height} · ${s.pixels.toLocaleString()} pixels`;
      detail.textContent='Full-range 8-bit rendered RGB preview. Y′ / Cb / Cr use BT.709 coefficients. All preview pixels included; log density is normalized per plot/channel. Vectorscope targets are 100% RGB primaries. These are preview scopes; native camera codes and encoded YUV legal range require separate measurement.';
      const p=s.luma_percentiles_code;
      stats.textContent=`Y′ code P10 / P50 / P90: ${[p[2],p[3],p[4]].map(v=>v.toFixed(1)).join(' / ')}. RGB endpoint fractions at 0: ${s.rgb_zero_fraction.map(v=>(v*100).toFixed(2)+'%').join(' / ')}; at 255: ${s.rgb_255_fraction.map(v=>(v*100).toFixed(2)+'%').join(' / ')}. Endpoint values alone do not establish source clipping.`;
      root.dataset.ready='true';root.dataset.revision=String(frame.revision);root.dataset.outputUs=String(frame.output_time_us);root.dataset.bypass=String(frame.bypass_color);
      return true;
    }
    return {show,clear,element:root};
  }
  window.NeptuneColorScopes={mount};
})();
