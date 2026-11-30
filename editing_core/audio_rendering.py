"""One canonical audio graph: editable layers, source-time envelopes and master mix."""
from pathlib import Path
import json
import math
import re
import subprocess
from owned_process import run as owned_run
import uuid
from ffmpeg_runtime import ffmpeg_executable
from .audio_models import AudioMixControls
from .timebase import output_frame_count


def role_of(item):
    return item.audio.role if item.audio else item.properties.get("role")


def envelope_expression(points, source_in_us, speed):
    if not points:
        return "1"
    # aeval evaluates t per SAMPLE after atempo; points live in SOURCE time.
    clock = f"({source_in_us}+t*{speed:.12g}*1000000)"
    if len(points)==1: return f"{points[0].gain:.10g}"
    def branch(start,end):
        if end-start==1:
            left,right=points[start],points[end]
            return f"({left.gain:.10g}+({right.gain-left.gain:.10g})*({clock}-{left.source_us})/{right.source_us-left.source_us})"
        middle=(start+end)//2
        return f"if(lt({clock},{points[middle].source_us}),{branch(start,middle)},{branch(middle,end)})"
    # Balanced branches stay below FFmpeg's expression nesting limit, even for
    # the full editable 512-point contract, without dropping automation points.
    result=branch(0,len(points)-1)
    return f"if(lt({clock},{points[0].source_us}),{points[0].gain:.10g},if(gte({clock},{points[-1].source_us}),{points[-1].gain:.10g},{result}))"


def build_audio_command(timeline, output_path, resolve_media, role=None):
    settings = AudioMixControls.model_validate(timeline.project_settings.get("audio_mix", {}))
    items = [item for track in timeline.tracks if track.kind == "audio" and not track.muted
             for item in track.items if item.enabled and (role is None or role_of(item) == role)]
    items = [item for item in items if timeline.media[item.media_id].has_audio is not False]
    if not items:
        return None
    inputs, filters, labels = [], [], []
    command = [ffmpeg_executable(), "-v", "error", "-y"]
    for item in items:
        if role_of(item) not in ("voice", "bgm", "ambience", "sfx"):
            raise ValueError("Unsupported audio role")
        asset = timeline.media[item.media_id]
        rights = asset.audio_rights
        if item.audio and (role_of(item) in ("bgm", "sfx") or (role_of(item) == "ambience" and not asset.width)) and settings.usage == "production":
            if not rights or rights.status not in ("owned", "licensed", "user_supplied"):
                raise ValueError(f"Audio asset is not cleared for production: {asset.resolver_uri}")
        key = (resolve_media(asset.resolver_uri), bool(item.properties.get("loop", False)))
        if key not in inputs:
            inputs.append(key)
            if key[1]: command += ["-stream_loop", "-1"]
            command += ["-i", key[0]]
        speed = item.speed_num / item.speed_den
        value, tempo = speed, []
        while value > 2: tempo.append("atempo=2"); value /= 2
        while value < .5: tempo.append("atempo=0.5"); value /= .5
        tempo.append(f"atempo={value:.12g}")
        length = (item.timeline_end_us-item.timeline_start_us)/1e6
        chain = f"[{inputs.index(key)}:a]atrim=start={item.source_in_us/1e6:.6f}:end={item.source_out_us/1e6:.6f},asetpts=PTS-STARTPTS,"
        chain += ",".join(tempo) + f",aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=pad_dur={length:.6f},"
        sample_count=((item.timeline_end_us-item.timeline_start_us)*48000+500000)//1000000
        # atempo can retain a decoder-dependent timestamp offset after source
        # trimming. Automation and placement use a fresh sample clock.
        chain += f"atrim=end_sample={sample_count},asetpts=N/SR/TB,volume={float(item.properties.get('gain',1)):.10g}"
        if item.audio:
            controls = item.audio
            if controls.highpass_hz: chain += f",highpass=f={controls.highpass_hz:.6f}"
            if controls.lowpass_hz: chain += f",lowpass=f={controls.lowpass_hz:.6f}"
            curve = envelope_expression(controls.envelope, item.source_in_us, speed)
            gain = 10**(controls.gain_db/20)
            chain += f",aeval=exprs='val(0)*{gain:.10g}*({curve})|val(1)*{gain:.10g}*({curve})'"
            if controls.pan:
                left, right = min(1., math.sqrt(1-controls.pan)), min(1., math.sqrt(1+controls.pan))
                chain += f",pan=stereo|c0={left:.10g}*c0|c1={right:.10g}*c1"
        else:
            # Existing legacy fades remain compatible; V1 uses source envelopes.
            for edge in ("in", "out"):
                fade = min(length, max(0, item.properties.get(f"fade_{edge}_us", 0)/1e6))
                if fade: chain += f",afade=t={edge}:st={0 if edge=='in' else length-fade:.6f}:d={fade:.6f}"
        delay = (item.timeline_start_us*48000+500000)//1000000
        label = f"a{len(labels)}"
        filters.append(chain + f",adelay={delay}S:all=1[{label}]")
        labels.append(f"[{label}]")
    duration = output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)*timeline.fps_den/timeline.fps_num
    numerator=output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)*timeline.fps_den*48000
    sample_count=(2*numerator+timeline.fps_num)//(2*timeline.fps_num)
    filters.append("".join(labels)+f"amix=inputs={len(labels)}:duration=longest:normalize=0,asetpts=N/SR/TB,apad=pad_dur={duration:.12f},atrim=end_sample={sample_count}[outa]")
    graph = ";".join(filters)
    # Windows command-line length must not constrain automation complexity.
    if len(graph) > 14000:
        script = Path(output_path).with_suffix(".filters.txt")
        script.write_text(graph, encoding="utf-8")
        command += ["-filter_complex_script", str(script)]
    else:
        command += ["-filter_complex", graph]
    command += ["-map", "[outa]", "-ar", "48000", "-c:a", "pcm_f32le", str(output_path)]
    return command


def run(command):
    result = owned_run(command, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-3000:])
    return result


def render_audio(timeline, temp_dir, resolve_media, role=None):
    output = Path(temp_dir)/f"canonical_audio_{uuid.uuid4().hex}.wav"
    command = build_audio_command(timeline, output, resolve_media, role)
    if command is None: return None
    run(command)
    settings = timeline.project_settings.get("audio_mix")
    if settings and role is None:
        settings = AudioMixControls.model_validate(settings)
        if settings.normalize:
            target = f"loudnorm=I={settings.target_lufs}:TP={settings.true_peak_db}:LRA={settings.loudness_range}"
            meter = run([ffmpeg_executable(),"-hide_banner","-i",str(output),"-af",target+":print_format=json","-f","null","-"])
            matches = re.findall(r'\{[^{}]*"input_i"[^{}]*\}',meter.stderr.decode(errors="replace"))
            if not matches: raise RuntimeError("Could not measure final audio loudness")
            measured = json.loads(matches[-1])
            if math.isfinite(float(measured["input_i"])):
                mapping = {"measured_I":"input_i","measured_TP":"input_tp","measured_LRA":"input_lra","measured_thresh":"input_thresh","offset":"target_offset"}
                params = ":".join(f"{key}={measured[value]}" for key,value in mapping.items())
                normalized = output.with_name(output.stem+"_master.wav")
                run([ffmpeg_executable(),"-v","error","-y","-i",str(output),"-af",target+":"+params+":linear=true","-ar","48000","-c:a","pcm_f32le",str(normalized)])
                output = normalized
    playable = output.with_name(output.stem+"_playback.wav")
    run([ffmpeg_executable(),"-v","error","-y","-i",str(output),"-c:a","pcm_s16le",str(playable)])
    return str(playable)
