/* Native movie review, using the existing cancellable performance job owner. */
(() => {
  'use strict'; const $ = id => document.getElementById(id);
  window.NeptuneTypographyMotion = {create({state, request, readChoice, onStarting, onReady, status}) {
    let serial = 0, job = null, ready = null;
    const player = $('delivery-motion-player');
    function cancel(id) {
      if (id) return fetch(`/api/performance/jobs/${id}/cancel`, {method:'POST',keepalive:true}).catch(() => {});
    }
    function invalidate() {
      serial++; const old = job; job = null; ready = null; cancel(old);
      player.pause(); player.removeAttribute('src'); player.load(); player.hidden = true;
      $('delivery-motion-note').textContent = ''; $('delivery-motion-cancel').disabled = true;
    }
    function bind(option) {
      const current = state(), fps = current?.canonical_timeline?.fps_num / current?.canonical_timeline?.fps_den || current?.video?.fps || 30;
      $('delivery-motion-start').value = option.start_us / 1e6;
      $('delivery-motion-end').value = Math.min(option.end_us / 1e6, option.start_us / 1e6 + 12, option.start_us / 1e6 + 360 / fps).toFixed(6);
    }
    const active = (generation, revision) => serial === generation && state()?.revision === revision;
    $('delivery-motion').onclick = async () => {
      let generation, revision;
      try {
        onStarting(); generation = serial; const chosen = readChoice(); revision = chosen.expected_revision;
        const start = Number($('delivery-motion-start').value), end = Number($('delivery-motion-end').value);
        if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start || end - start > 12.000001) throw Error('Choose a positive motion section of at most 12 seconds.');
        status('Preparing a native moving draft with the edited audio…');
        const submitted = await request('/api/typography/delivery/motion-preview', {...chosen,start_us:Math.round(start*1e6),end_us:Math.round(end*1e6)});
        if (!active(generation,chosen.expected_revision)) {await cancel(submitted.id); return;}
        job = submitted.id; $('delivery-motion-cancel').disabled = false;
        let result = submitted;
        while (['queued','running','cancel_requested'].includes(result.phase)) {
          await new Promise(resolve => setTimeout(resolve,500));
          if (!active(generation,chosen.expected_revision)) return;
          result = await request(`/api/performance/jobs/${job}`);
          if (!active(generation,chosen.expected_revision)) return;
        }
        const id = job; job = null; $('delivery-motion-cancel').disabled = true;
        if (result.stale || result.phase !== 'completed' || !result.files?.video) throw Error(result.error || `Moving draft ${result.phase}.`);
        const review = result.review;
        if (review?.policy !== 'native-type-motion-review-v1' || review.delivery_id !== chosen.delivery_id || review.choice !== chosen.alternative_id || review.revision !== chosen.expected_revision || !/^[a-f0-9]{64}$/.test(review.plan_sha256)) throw Error('Moving draft belongs to a different choice.');
        const url = `/api/performance/jobs/${id}/files/video`;
        ready = {generation,chosen,review,url}; player.src = url; player.hidden = false; player.load();
        $('delivery-motion-note').textContent = `Output ${(review.output_start_us/1e6).toFixed(3)}–${(review.output_start_us/1e6+review.duration_seconds).toFixed(3)} s · ${review.frames} native frames. Play to review the words, movement and sound together.`;
      } catch(error) {
        if (generation !== undefined && revision !== undefined && !active(generation,revision)) return;
        const old=job; job=null; cancel(old); $('delivery-motion-cancel').disabled=true; status(error.message);
      }
    };
    player.addEventListener('loadedmetadata', () => {
      if (!ready || !active(ready.generation,ready.chosen.expected_revision)) return;
      if (player.getAttribute('src')!==ready.url || !Number.isFinite(player.duration) || player.duration<=0) return;
      onReady(ready.chosen,ready.review.plan_sha256);
      status('Moving draft ready. Review this excerpt with sound before confirming the choice.');
    });
    player.addEventListener('error', () => {
      if (ready && active(ready.generation,ready.chosen.expected_revision)) {onStarting();status('Moving draft could not load; refresh the current source and try again.');}
    });
    $('delivery-motion-cancel').onclick = () => {onStarting();status('Motion review cancelled; waiting for the worker to release its resources.');};
    for (const id of ['delivery-motion-start','delivery-motion-end']) $(id).addEventListener('input',onStarting);
    window.addEventListener?.('pagehide',invalidate);
    return {invalidate,bind};
  }};
})();
