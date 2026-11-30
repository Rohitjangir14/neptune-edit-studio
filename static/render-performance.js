/* Measured work only: stage counters/times are not utilization percentages. */
(function (root) {
  'use strict';
  const seconds = value => typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(2)}s` : '—';
  function describe(report) {
    if (!report || !Object.keys(report).length) return null;
    const labels = {setup: 'Preparing renderer', pictures: 'Building pictures', encoder: 'Finishing video',
      audio: 'Preparing soundtrack', mux: 'Joining picture and sound', publish: 'Checking and saving',
      cached_export: 'Reusing completed export', complete: 'Finished'};
    const execution = report.execution || {};
    const phase = report.export_cache_hit ? 'cached_export' : report.phase;
    const summary = [labels[phase] || 'Processing details'];
    if(execution.requested_backend==='cpu')summary.push('CPU rendering selected');
    if (Number.isFinite(report.frames_done) && report.total_frames) summary.push(`${report.frames_done}/${report.total_frames} frames`);
    const devices = [...new Set([execution.color_device, execution.composition_device].filter(Boolean))];
    const work = [];
    if (execution.color_gpu_frames) work.push(`colour ${execution.color_gpu_frames} frames`);
    if (execution.composition_gpu_frames) work.push(`layers ${execution.composition_gpu_frames} frames`);
    if (work.length) summary.push(`${devices.join(' + ') || 'GPU'}: ${work.join(', ')}`);
    if (execution.color_cpu_frames || execution.composition_cpu_frames) summary.push('CPU reference work included');
    if (report.stages?.encoder) summary.push(`Encoder: ${report.stages.encoder}`);
    const c = report.components || {};
    const timings = [['Decode', c.decode_seconds], ['Framing', c.transform_seconds], ['Colour', c.color_seconds],
      ['Layers', c.composition_seconds], ['Cache reads', c.cache_read_seconds], ['Cache writes', c.cache_write_seconds],
      ['Encoder finish', report.stages?.encoder_drain_seconds], ['Soundtrack wait', report.stages?.audio_wait_or_render_seconds],
      ['Join picture/sound', report.stages?.mux_seconds]]
      .filter(([, value]) => Number.isFinite(value)).map(([label, value]) => `${label}: ${seconds(value)}`);
    const elapsed = report.wall_seconds ?? report.elapsed_seconds;
    if (Number.isFinite(elapsed)) timings.unshift(`Elapsed: ${seconds(elapsed)}`);
    const reasons = (execution.fallback_reasons || []).map(reason => `CPU fallback: ${reason}`);
    if(report.stages?.encoder_fallback)reasons.push(`Encoder fallback: ${report.stages.encoder_fallback}`);
    return {summary: summary.join(' · '), details: [...timings, ...reasons,
      'Stage times may overlap; they do not add up to elapsed time.'].join('\n')};
  }
  function render(container, report) {
    if (!container) return;
    const value = describe(report); container.hidden = !value;
    if (!value) return;
    const summary = container.querySelector('[data-performance-summary]');
    const details = container.querySelector('[data-performance-times]');
    if (summary) summary.textContent = value.summary;
    if (details) details.textContent = value.details;
  }
  const api = {describe, render};
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.NeptunePerformance = api;
})(typeof window !== 'undefined' ? window : globalThis);
