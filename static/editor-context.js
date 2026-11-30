/* Selection context only. Project data and all edits remain in the existing controllers. */
(function () {
  'use strict';
  const keys = ['kind', 'id', 'track_id', 'expected_revision', 'project_id', 'output_us'];
  function parse(search = '') {
    const params = new URLSearchParams(search);
    const context = { requested: keys.some(key => params.has(key)), errors: [] };
    for (const key of keys) if (params.has(key)) context[key] = params.get(key);
    if (!context.requested) return context;
    if (!['item', 'layer'].includes(context.kind) || !context.id) context.errors.push('The selected object reference is incomplete.');
    for (const key of ['expected_revision', 'output_us']) {
      if (context[key] !== undefined) {
        if (!/^\d+$/.test(context[key]) || !Number.isSafeInteger(Number(context[key])) || (key === 'expected_revision' && Number(context[key]) < 1)) {
          context.errors.push(`Invalid ${key === 'output_us' ? 'output time' : 'project revision'}.`);
        } else context[key] = Number(context[key]);
      }
    }
    return context;
  }
  function resolve(state, context, editor) {
    if (!context.requested) return { status: 'none', allowed: true, target: null, track: null };
    if (context.errors.length) return { status: 'invalid', allowed: false, reason: context.errors.join(' ') };
    const timeline = state?.canonical_timeline;
    if (!timeline) return { status: 'unknown', allowed: false, reason: 'The selected object requires a canonical project.' };
    if (context.project_id !== undefined && context.project_id !== timeline.project_id) {
      return { status: 'unknown', allowed: false, reason: 'The selected project identity cannot be verified in this project.' };
    }
    let target, track;
    if (context.kind === 'item') {
      for (const candidate of timeline.tracks || []) {
        const item = (candidate.items || []).find(row => row.item_id === context.id);
        if (item) { target = item; track = candidate; break; }
      }
      if (target && context.track_id !== undefined && context.track_id !== track.track_id) {
        return { status: 'unknown', allowed: false, reason: 'The selected item is not on the requested track.' };
      }
    } else {
      target = (timeline.composition?.layers || []).find(row => row.layer_id === context.id);
      if (context.track_id !== undefined) return { status: 'invalid', allowed: false, reason: 'Composition layers do not use timeline track identity.' };
    }
    if (!target) return { status: 'unknown', allowed: false, reason: `Selected ${context.kind} ${context.id} is absent from this revision. No replacement object was selected.` };
    const result = { target, track };
    if ((editor === 'audio' && (context.kind !== 'item' || track?.kind !== 'audio')) ||
        (editor === 'typography' && (context.kind !== 'layer' || !target.content?.typography_v1)) ||
        (editor === 'color' && (context.kind !== 'item' || track?.kind !== 'video'))) {
      return { ...result, status: 'wrong_type', allowed: false, reason: 'This workspace does not edit the selected object type.' };
    }
    if (context.expected_revision !== undefined && context.expected_revision !== state.revision) {
      return { ...result, status: 'stale', allowed: false, reason: `Selection came from revision ${context.expected_revision}; the project is now revision ${state.revision}. Refresh to inspect this same object before editing.` };
    }
    return { ...result, status: 'ready', allowed: true };
  }
  function href(state, context, outputUs = context.output_us, path = '/') {
    if (!context.kind || !context.id) return path;
    const query = new URLSearchParams({ kind: context.kind, id: context.id, expected_revision: String(state.revision) });
    if (context.kind === 'item' && context.track_id !== undefined) query.set('track_id', context.track_id);
    if (state.canonical_timeline?.project_id !== undefined) query.set('project_id', state.canonical_timeline.project_id);
    if (Number.isSafeInteger(outputUs) && outputUs >= 0) query.set('output_us', String(outputUs));
    return `${path}?${query}`;
  }
  function create({ editor, banner, returnLink, search = window.location.search }) {
    const context = parse(search);
    let state, result = { status: 'none', allowed: !context.requested };
    function paint() {
      if (banner) {
        banner.hidden = !context.requested;
        banner.dataset.contextStatus = result.status;
        banner.textContent = result.reason || (result.target ? `Selected ${context.kind}: ${context.id}${result.track ? ' · track ' + result.track.track_id : ''} · revision ${state.revision}` : '');
      }
      if (returnLink && state) {
        if (['invalid', 'unknown'].includes(result.status)) {
          // Keep a rejected reference rejected when returning to the main Studio.
          const query = new URLSearchParams();
          for (const key of keys) if (context[key] !== undefined) query.set(key, String(context[key]));
          returnLink.href = query.size ? '/?' + query : '/';
        } else returnLink.href = href(state, context);
      }
    }
    return {
      get context() { return context; },
      get result() { return result; },
      bind(currentState, { acknowledgeRevision = false } = {}) {
        state = currentState;
        const current = resolve(state, context, editor);
        if (acknowledgeRevision && current.status === 'stale') context.expected_revision = state.revision;
        result = resolve(state, context, editor);
        if (acknowledgeRevision && result.allowed && context.requested && window.history?.replaceState && window.location.pathname) {
          window.history.replaceState(null, '', href(state, context, context.output_us, window.location.pathname));
        }
        paint();
        return result;
      },
      assertMutation() {
        if (!result.allowed) throw Error(result.reason || 'Refresh the selected object before editing.');
      },
      setOutputUs(value) {
        if (Number.isSafeInteger(value) && value >= 0) { context.output_us = value; paint(); }
      },
      mark(element, { kind, id, track_id, ids = [] }) {
        element.dataset.editorTargetKind = kind;
        element.dataset.editorTargetId = id;
        if (track_id !== undefined) element.dataset.editorTrackId = track_id;
        const selected = !!result.target && context.kind === kind && (context.id === id || ids.includes(context.id)) &&
          (context.track_id === undefined || context.track_id === track_id);
        element.dataset.editorSelected = String(selected);
        if (selected) {
          element.setAttribute('aria-label', `Selected ${kind} ${context.id}`);
          const scroll = () => element.scrollIntoView?.({ block: 'nearest' });
          if (typeof requestAnimationFrame === 'function') requestAnimationFrame(scroll);
        }
        return selected;
      }
    };
  }
  window.NeptuneEditorContext = { parse, resolve, href, create };
})();
