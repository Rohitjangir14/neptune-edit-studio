/* Saved output-clock replay only. No transcription, alignment or project writes. */
(() => {
  'use strict';
  window.NeptuneCaptionAudition = {create({audio, isCurrent, status}) {
    let revision = null, source = null, serial = 0, active = null, frame = null, cancelWait = null;
    function cancel(message) {
      serial++; active = null;
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
      if (cancelWait) cancelWait();
      audio.pause();
      if (message !== undefined) status(message);
    }
    function clear() {
      cancel(''); revision = null; source = null;
      audio.removeAttribute('src'); audio.preload = 'none'; audio.load();
    }
    function bind(nextRevision) {
      clear();
      if (!Number.isSafeInteger(nextRevision) || nextRevision < 0) throw Error('Replay needs a saved project revision.');
      revision = nextRevision; source = `/api/timeline/audio?revision=${revision}&role=mix`;
      audio.src = source;
    }
    const current = (token, rev) => token === serial && revision === rev && isCurrent(rev) && audio.getAttribute('src') === source;
    function waitFor(event, ready, begin) {
      if (ready()) return Promise.resolve(true);
      return new Promise((resolve, reject) => {
        let timer;
        const clean = () => {
          clearTimeout(timer); audio.removeEventListener(event, done); audio.removeEventListener('error', failed);
          if (cancelWait === cancelled) cancelWait = null;
        };
        const done = () => { if (ready()) { clean(); resolve(true); } };
        const failed = () => { clean(); reject(Error('Edited audio could not load or seek. Refresh the saved edit and try again.')); };
        const cancelled = () => { clean(); resolve(false); };
        cancelWait = cancelled; audio.addEventListener(event, done); audio.addEventListener('error', failed);
        timer = setTimeout(() => { clean(); reject(Error('Audio replay timed out. Try the audio controls or refresh.')); }, 15000);
        try { begin?.(); } catch (error) { clean(); reject(error); }
      });
    }
    function tick() {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
      if (!active) return;
      if (!current(active.token, active.revision)) { cancel('Replay stopped because the review changed.'); return; }
      if (audio.currentTime >= active.end) { cancel('Replay finished. Check the words against what you heard.'); return; }
      if (!audio.paused) frame = requestAnimationFrame(tick);
    }
    async function listen(startUs, endUs, label) {
      if (!Number.isSafeInteger(startUs) || !Number.isSafeInteger(endUs) || startUs < 0 || endUs <= startUs)
        throw Error('Replay needs a positive saved output-time interval.');
      if (revision === null || !isCurrent(revision)) throw Error('Refresh the caption review before replaying.');
      cancel(); const token = serial, rev = revision;
      try {
        status(`Loading ${label} from saved revision ${rev}…`);
        audio.preload = 'metadata';
        if (!await waitFor('loadedmetadata', () => audio.readyState >= 1, () => audio.load()) || !current(token, rev)) return;
        if (!Number.isFinite(audio.duration) || endUs / 1e6 > audio.duration + .000001)
          throw Error('The saved interval is outside the edited audio. Review its timing before replaying.');
        const start = Math.max(0, startUs / 1e6 - .25), end = Math.min(audio.duration, endUs / 1e6 + .25);
        audio.currentTime = start;
        if (!await waitFor('seeked', () => !audio.seeking) || !current(token, rev)) return;
        active = {token, revision: rev, end};
        await audio.play();
        if (!current(token, rev)) return;
        status(`${label} · saved revision ${rev} · output ${start.toFixed(3)}–${end.toFixed(3)} s, with up to 0.25 s context. Replay stops approximately at the end.`);
        tick();
      } catch (error) {
        if (!current(token, rev)) return;
        cancel(); throw error;
      }
    }
    audio.addEventListener('timeupdate', () => {
      if (active && (audio.currentTime >= active.end || !current(active.token, active.revision))) tick();
    });
    audio.addEventListener('pause', () => { if (active && audio.paused) cancel('Replay paused.'); });
    audio.addEventListener('ended', () => { if (active) cancel('Replay finished.'); });
    audio.addEventListener('error', () => { if (active) cancel('Edited audio is unavailable. Refresh the review.'); });
    return {bind, clear, listen, stop: () => cancel('Replay stopped.')};
  }};
})();
