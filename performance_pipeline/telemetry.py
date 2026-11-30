"""Small per-export measurements for UI status; no fabricated utilization/ETA."""
import time


def color_status(report):
    nested=[value for value in (report.get('vnext'),report.get('vnext_first_still')) if value]
    return {**report,'gpu_frames':report.get('gpu_frames',0)+sum(v.get('gpu_frames',0) for v in nested),
        'cpu_frames':report.get('cpu_frames',0)+sum(v.get('cpu_frames',0) for v in nested),
        'device':report.get('device') or next((v.get('device') for v in nested if v.get('device')),None),
        'fallback_reason':report.get('fallback_reason') or next((v.get('fallback_reason') for v in nested if v.get('fallback_reason')),None)}

def execution_delta(color,composition,baseline):
    color=color_status(color)
    result={'color_device':color.get('device'),'composition_device':composition.get('device'),
        'color_gpu_frames':max(0,color.get('gpu_frames',0)-baseline[0]),
        'composition_gpu_frames':max(0,composition.get('gpu_frames',0)-baseline[1]),
        'color_cpu_frames':max(0,color.get('cpu_frames',0)-baseline[2]),
        'composition_cpu_frames':max(0,composition.get('cpu_frames',0)-baseline[3]),'fallback_reasons':[]}
    for label,status,count in (('Colour',color,result['color_cpu_frames']),('Layers',composition,result['composition_cpu_frames'])):
        if count:
            result['fallback_reasons'].append(label+': '+str(status.get('fallback_reason') or status.get('last_cpu_reason') or 'GPU execution was not admitted for this work'))
    return result


class ExportTelemetry:
    def __init__(self,callback,color,composition,total_frames,backend='auto'):
        self.callback=callback;self.color=color;self.composition=composition
        self.total_frames=total_frames;self.start=time.perf_counter();self.last=0.;self.phase='setup'
        self.backend=backend
        c,g=color_status(color.status()),composition.status()
        self.baseline=(c.get('gpu_frames',0),g.get('gpu_frames',0),c.get('cpu_frames',0),g.get('cpu_frames',0))
    def execution(self):
        result=execution_delta(self.color.status(),self.composition.status(),self.baseline)
        result['requested_backend']=self.backend
        return result
    def emit(self,metrics,readers,*,phase=None,force=False):
        if phase is not None:self.phase=phase;force=True
        if not self.callback:return
        now=time.perf_counter()
        if not force and now-self.last<.5:return
        self.last=now
        components={k:sum(r.timings.get(k,0)+r.reader.timings.get(k,0) for r in readers)
            for k in ('decode_seconds','transform_seconds','color_seconds','composition_seconds','cache_read_seconds','cache_write_seconds')}
        self.callback({'phase':self.phase,'elapsed_seconds':now-self.start,
            'frames_done':min(self.total_frames,metrics.get('last_output_frame',-1)+1),
            'total_frames':self.total_frames,'components':components,
            'stages':{k:v for k,v in metrics.items() if k in ('encoder','encoder_fallback','encoder_drain_seconds','audio_wait_or_render_seconds','mux_seconds')},
            'execution':self.execution()})
