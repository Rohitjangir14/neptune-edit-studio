"""Bounded native movie utility; shared Runtime owns work and saved mix."""
import io,time,wave
from fractions import Fraction
from pathlib import Path
from editing_core.provenance import content_sha256,save_manifest
from editing_core.timebase import output_frame_count,output_frame_time_us
from editing_core.export_validation import validate_source_endpoints
from owned_process import run as owned_run
MAX_US=12000000
MAX_FRAMES=360
MAX_PNG_BYTES=256*1024*1024

def frame_window(timeline,start_us,end_us):
    if not 0<=start_us<end_us<=timeline.duration_us or end_us-start_us>MAX_US:
        raise ValueError('Review a positive section of at most 12 seconds within this text window')
    den=1000000*timeline.fps_den
    first=max(0,start_us*timeline.fps_num//den-1)
    while output_frame_time_us(first,timeline.fps_num,timeline.fps_den)<start_us:first+=1
    stop=max(first,end_us*timeline.fps_num//den-1)
    while output_frame_time_us(stop,timeline.fps_num,timeline.fps_den)<end_us:stop+=1
    stop=min(stop,output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den))
    if not 0<stop-first<=MAX_FRAMES:raise ValueError('Choose a section containing 1..360 native frames')
    return first,stop

def _round_fraction(value):return (2*value.numerator+value.denominator)//(2*value.denominator)

def crop_mix(payload,destination,first,stop,fps_num,fps_den,*,tail_duration_us=None):
    """Lossless sample crop of the existing complete output mix; no remapping."""
    if not payload:return None
    from performance_pipeline.audio_payload import AudioPayload
    source=str(payload.path) if isinstance(payload,AudioPayload) else io.BytesIO(payload)
    with wave.open(source,'rb') as reader:
        rate=reader.getframerate();a=_round_fraction(Fraction(first*fps_den*rate,fps_num));b=_round_fraction(Fraction(stop*fps_den*rate,fps_num))
        if reader.getcomptype()!='NONE':raise ValueError('Saved mix must be PCM')
        available=reader.getnframes();padding=max(0,b-available)
        if padding:
            canonical=round(tail_duration_us*rate/1000000) if tail_duration_us is not None else None
            if canonical is None or abs(available-canonical)>1 or padding>_round_fraction(Fraction(fps_den*rate,fps_num))+1 or a>available:
                raise ValueError('Saved mix does not cover this exact native frame window')
        reader.setpos(a);data=reader.readframes(min(b,available)-a);parameters=reader.getparams()
        if padding:data+=(b'\x80' if reader.getsampwidth()==1 else b'\0'*reader.getsampwidth())*reader.getnchannels()*padding
        if len(data)!=(b-a)*reader.getnchannels()*reader.getsampwidth():raise ValueError('Saved mix ended before the review window')
    with wave.open(str(destination),'wb') as writer:
        writer.setparams(parameters);writer.writeframes(data)
    return {'file':Path(destination).name,'sample_rate':rate,'first_sample':a,'stop_sample':b,'sha256':content_sha256(destination)}

def check_movie(path,public):
    """Keep the normal export's playable native-frame count/rate admission."""
    import cv2
    capture=cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened() or int(capture.get(cv2.CAP_PROP_FRAME_COUNT))!=public['frames']:
            raise ValueError('Motion movie frame count differs from the native clock')
        if abs(capture.get(cv2.CAP_PROP_FPS)-public['fps_num']/public['fps_den'])>1e-5:
            raise ValueError('Motion movie frame rate differs from the native clock')
    finally:capture.release()

def submit_native(runtime,candidate,current_revision,public,verify_current,*,captions_visible=True,overlays_visible=True,audio_role='mix',tail_duration_us=None,source_check=None,movie_check=None,encode=None):
    source_check=source_check or validate_source_endpoints
    movie_check=movie_check or check_movie
    encode=encode or owned_run
    def operation(snapshot,work,cancelled,audio):
        from editing_core.api import render_composition_preview,CompositionPreviewResources
        from ffmpeg_runtime import ffmpeg_executable
        from hw_encoder import get_encoder_cli_args
        began=time.perf_counter();verify_current();rows=[];total=0
        class Snapshot:
            def get_state(self):return snapshot['state']
        def guard():
            if cancelled():raise RuntimeError('Obsolete/cancelled motion review')
        source_checks=source_check(snapshot['timeline'],runtime.resolve,cancelled)
        with CompositionPreviewResources() as resources:
            for local,index in enumerate(range(public['first_frame'],public['stop_frame'])):
                guard();stamp=output_frame_time_us(index,public['fps_num'],public['fps_den'])
                response=render_composition_preview(Snapshot(),stamp,revision=public['revision'],include_captions=True,captions_visible=captions_visible,overlays_visible=overlays_visible,_resources=resources)
                if response.status_code!=200:raise ValueError('Native moving frame unavailable: '+response.body.decode(errors='replace')[:500])
                total+=len(response.body)
                if total>MAX_PNG_BYTES:raise ValueError('Motion frames exceed the bounded review storage budget')
                file=work/f'frame_{local:06d}.png';file.write_bytes(response.body)
                rows.append({'index':index,'time_us':stamp,'file':file.name,'sha256':content_sha256(file)})
        guard()
        while not audio.done():
            guard();time.sleep(.05)
        mix=crop_mix(audio.result(),work/'review_audio.wav',public['first_frame'],public['stop_frame'],public['fps_num'],public['fps_den'],tail_duration_us=tail_duration_us)
        guard();verify_current()
        staged=work/'motion-staged.mp4';command=[ffmpeg_executable(),'-v','error','-y','-framerate',f"{public['fps_num']}/{public['fps_den']}",'-i',str(work/'frame_%06d.png')]
        if mix:command+=['-i',str(work/mix['file']),'-map','0:v:0','-map','1:a:0','-c:a','aac','-b:a','192k']
        else:command+=['-an']
        command+=['-vf','pad=ceil(iw/2)*2:ceil(ih/2)*2',*get_encoder_cli_args('libx264'),'-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709','-color_range','tv','-t',f"{public['duration_seconds']:.12f}",'-movflags','+faststart',str(staged)]
        encoded=encode(command,capture_output=True,timeout=120)
        if encoded.returncode:raise RuntimeError('Motion review encoding failed: '+encoded.stderr.decode(errors='replace')[-1500:])
        movie_check(staged,public)
        guard();verify_current()
        if not runtime.valid_media(snapshot):raise ValueError('Source changed before motion review publication')
        receipt={'review':public,'native_frames':rows,'audio_crop':mix,'video_sha256':content_sha256(staged),'native_png_bytes':total}
        save_manifest(work/'motion.json',receipt);staged.replace(work/'review.mp4')
        # These are this operation's newly generated, hash-proven intermediates.
        # Keep first/middle/last PNGs and all hashes, rather than retaining up to
        # 256 MiB of rebuildable frames for every completed preview.
        keep={0,len(rows)//2,len(rows)-1};owned=work.resolve()
        for n,row in enumerate(rows):
            if n in keep:continue
            file=work/row['file']
            if file.resolve().parent!=owned or content_sha256(file)!=row['sha256']:
                raise ValueError('Review intermediate changed; preserve it for recovery')
            file.unlink()
        return {'policy':public['policy'],'wall_seconds':time.perf_counter()-began,'frames':len(rows),'source_endpoints_checked':source_checks,'native_png_bytes':total,'preview_resources':resources.metrics,'plan_sha256':public.get('plan_sha256'),'audio_crop':mix,'video_sha256':receipt['video_sha256']}
    verify_current()
    options={'review_audio_role':audio_role} if audio_role!='mix' else {}
    return runtime.submit(candidate,current_revision,review_operation=operation,review_metadata=public,**options)
