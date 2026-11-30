"""Isolated, one-job inference process. No project writes or network model fetch.

The only upstream adapter replaces eager video loading with exact-PTS bounded
frames. Forward-only memory pruning retains every frame consulted by the pinned
SAM2 memory/pointer lookback. It never resets tracking at chunk boundaries.
"""
from __future__ import annotations
import os,sys,json,time,importlib
from pathlib import Path
from fractions import Fraction
from collections import OrderedDict

def run(payload):
    root=Path(payload['repo']).resolve()
    dependencies=Path(payload.get('dependencies',root/'data/masking_dependencies')).resolve()
    sys.path[:0]=[str(dependencies),str(root)]
    os.environ['HF_HUB_OFFLINE']='1';os.environ['HF_HUB_DISABLE_TELEMETRY']='1'
    import cv2,numpy as np,torch,psutil
    from PIL import Image
    from temporal_masking.contracts import Request,Evidence,ObjectEvidence,Frame,identity_id
    from temporal_masking.quality import Observer,geometry
    from editing_core.provenance import content_sha256
    from editing_core.source_clock import presentation_index
    from editing_core.pts_decoder import PTSDecoder
    request=Request.model_validate(payload['request']);source=Path(payload['source']);out=Path(payload['output']);out.mkdir(exist_ok=True)
    if content_sha256(source)!=request.source_sha256:raise ValueError('Source content changed before inference')
    torch.set_num_threads(8);torch.manual_seed(0);np.random.seed(0)
    torch.use_deterministic_algorithms(True)
    if request.device=='cuda':
        if not torch.cuda.is_available():raise RuntimeError('Requested CUDA inference is unavailable; choose explicit CPU fallback')
        torch.cuda.set_per_process_memory_fraction(.65);torch.cuda.reset_peak_memory_stats()
    start=time.perf_counter();metrics={'segmentation_runs':0,'tracking_steps':0,'matting_runs':0,'device':request.device,'torch':torch.__version__,'precision':'float32','gpu_model_steps':0,'max_retained_history':0,'max_live_frames':0}
    still=source.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.bmp','.tif','.tiff')
    stamps=(Fraction(0),) if still else presentation_index(str(source))
    if request.last_frame>=len(stamps) or (still and request.first_frame!=request.last_frame):raise ValueError('Source frame interval is outside media')
    decoder=None if still else PTSDecoder(str(source),stamps)
    native=np.asarray(Image.open(source).convert('RGB')).copy() if still else cv2.cvtColor(decoder.read(request.first_frame),cv2.COLOR_BGR2RGB)
    sh,sw=native.shape[:2];scale=min(1,request.max_side/max(sh,sw));w,h=round(sw*scale),round(sh*scale)
    class Frames:
        def __init__(self):self.rgb=OrderedDict();self.tensors=OrderedDict();self.image_size=1024
        def __len__(self):return request.last_frame-request.first_frame+1
        def frame(self,index):
            if not 0<=index<len(self):raise IndexError(index)
            if index not in self.rgb:
                f=native if still or index==0 else cv2.cvtColor(decoder.read(request.first_frame+index),cv2.COLOR_BGR2RGB)
                self.rgb[index]=cv2.resize(f,(w,h),interpolation=cv2.INTER_AREA) if (w,h)!=(sw,sh) else f.copy()
                while len(self.rgb)>2:self.rgb.popitem(last=False)
            metrics['max_live_frames']=max(metrics['max_live_frames'],len(self.rgb))
            return self.rgb[index]
        def __getitem__(self,index):
            if index not in self.tensors:
                # Match upstream PIL RGB resize/normalization, without JPEG
                # transcodes or average-FPS decoding of canonical media.
                rgb=np.asarray(Image.fromarray(self.frame(index)).resize((self.image_size,self.image_size))).copy()
                tensor=torch.from_numpy(rgb).permute(2,0,1).float()/255
                self.tensors[index]=(tensor-torch.tensor([.485,.456,.406])[:,None,None])/torch.tensor([.229,.224,.225])[:,None,None]
                while len(self.tensors)>2:self.tensors.popitem(last=False)
            return self.tensors[index]
    frames=Frames()
    if request.provider=='sam2.1-tiny':
        sys.path.insert(0,str(root/'data/masking_models/sam2'))
        from sam2.build_sam import build_sam2_video_predictor
        predictor=build_sam2_video_predictor('configs/sam2.1/sam2.1_hiera_t.yaml',str(root/'data/masking_models/sam2.1_hiera_tiny.pt'),device=request.device,hydra_overrides_extra=['++model.compile_image_encoder=False'],apply_postprocessing=True)
        module=importlib.import_module('sam2.sam2_video_predictor')
    else:
        sys.path.insert(0,str(root/'data/masking_models/EfficientTAM'))
        from efficient_track_anything.build_efficienttam import build_efficienttam_video_predictor
        predictor=build_efficienttam_video_predictor('configs/efficienttam/efficienttam_ti_512x512.yaml',str(root/'data/masking_models/efficienttam/efficienttam_ti_512x512.pt'),device=request.device,hydra_overrides_extra=['++model.compile_image_encoder=False'],apply_postprocessing=True)
        module=importlib.import_module('efficient_track_anything.efficienttam_video_predictor')
    # Explicitly disabled: upstream optional custom CUDA hole-filling extension.
    predictor.fill_hole_area=0;predictor.non_overlap_masks=True
    frames.image_size=predictor.image_size
    matte=None
    if request.refinement=='vitmatte-small':
        from transformers import VitMatteImageProcessor,VitMatteForImageMatting
        matte=VitMatteForImageMatting.from_pretrained(root/'data/masking_models/vitmatte',local_files_only=True,use_safetensors=True).to(request.device).eval()
        processor=VitMatteImageProcessor.from_pretrained(root/'data/masking_models/vitmatte',local_files_only=True)
    metrics['model_load_seconds']=time.perf_counter()-start
    objects=[ObjectEvidence(identity_id=identity_id(request.source_sha256,t.target_id),target=t,frames=[Frame(index=request.first_frame,pts_num=0,pts_den=1,alpha_file='pending.png',alpha_sha256='0'*64,occupancy_file='pending.png',occupancy_sha256='0'*64,bounds=None,centroid=None,quality={'decision':'ABSTAIN','identity':'lost','reasons':['pending'],'measurements':{}})]) for t in request.targets]
    for obj in objects:obj.frames=[]
    observers=[Observer() for t in request.targets]
    old_loader=module.load_video_frames;module.load_video_frames=lambda **kwargs:(frames,h,w)
    try:
        with torch.inference_mode():
            state=predictor.init_state(str(source),offload_video_to_cpu=True,offload_state_to_cpu=True)
            for oi,target in enumerate(request.targets):
                points=np.array([[p.x*w,p.y*h] for p in target.points],np.float32) if target.points else None
                labels=np.array([int(p.foreground) for p in target.points],np.int32) if target.points else None
                box=np.array(target.box,np.float32)*np.array([w,h,w,h]) if target.box else None
                predictor.add_new_points_or_box(state,frame_idx=0,obj_id=oi,points=points,labels=labels,box=box)
                metrics['segmentation_runs']+=1
            lookback=max(predictor.max_obj_ptrs_in_encoder,(predictor.num_maskmem-1)*predictor.memory_temporal_stride_for_eval+2)
            metrics['memory_lookback_frames']=lookback;metrics['tracking_started_seconds']=time.perf_counter()-start
            for fi,ids,scores in predictor.propagate_in_video(state):
                frame_start=time.perf_counter();rgb=frames.frame(fi)
                masks=(scores[:,0]>0).cpu().numpy().astype(np.uint8)*255
                metrics['gpu_model_steps']+=len(ids) if request.device=='cuda' else 0
                alphas=[]
                for oi in ids:
                    occupancy=masks[oi];alpha=occupancy.copy()
                    if matte is not None and occupancy.any():
                        radius=max(3,round(max(h,w)*.012));kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1))
                        binary=(occupancy>127).astype(np.uint8)
                        trimap=np.where(cv2.erode(binary,kernel)>0,255,np.where(cv2.dilate(binary,kernel)>0,128,0)).astype(np.uint8)
                        inputs=processor(images=Image.fromarray(rgb),trimaps=Image.fromarray(trimap),return_tensors='pt').to(request.device)
                        a=matte(**inputs).alphas[0,0,:h,:w].float().cpu().numpy();a[trimap==0]=0;a[trimap==255]=1
                        if not np.isfinite(a).all():raise RuntimeError('Matting returned non-finite pixels')
                        alpha=np.rint(np.clip(a,0,1)*255).astype(np.uint8);metrics['matting_runs']+=1
                    alphas.append(alpha)
                # Visible objects must not each claim the same opaque foreground.
                # Record overlap ambiguity rather than averaging identities.
                overlaps=np.sum(np.stack(alphas)>127,axis=0)>1
                for oi,alpha in zip(ids,alphas):
                    occupancy=masks[oi];output=state['output_dict_per_obj'][oi]
                    row=output['cond_frame_outputs'].get(fi,output['non_cond_frame_outputs'].get(fi))
                    presence=float(row['object_score_logits'].float().cpu().item())
                    quality=observers[oi].assess(rgb,occupancy,alpha,presence,refined=matte is not None,points=request.targets[oi].points if fi==0 else None)
                    overlap=float(((alpha>127)&overlaps).sum()/max(1,(alpha>127).sum()));quality.measurements['cross_object_overlap_fraction']=overlap
                    if overlap>.02:quality.decision='ABSTAIN';quality.identity='uncertain';quality.reasons.append('overlapping_object_identity');observers[oi].lost=True
                    basename=f'{oi}_{request.first_frame+fi:06d}';ap=out/(basename+'_alpha.png');mp=out/(basename+'_occupancy.png')
                    if not cv2.imwrite(str(ap),alpha) or not cv2.imwrite(str(mp),occupancy):raise OSError('Could not persist mask evidence')
                    bounds,centroid=geometry(alpha);pts=stamps[request.first_frame+fi]
                    objects[oi].frames.append(Frame(index=request.first_frame+fi,pts_num=pts.numerator,pts_den=pts.denominator,alpha_file=ap.name,alpha_sha256=content_sha256(ap),occupancy_file=mp.name,occupancy_sha256=content_sha256(mp),bounds=bounds,centroid=centroid,quality=quality))
                if fi>0:metrics['tracking_steps']+=len(ids)
                for output in state['output_dict_per_obj'].values():
                    history=output['non_cond_frame_outputs']
                    for old in list(history):
                        if old<fi-lookback+1:del history[old]
                    metrics['max_retained_history']=max(metrics['max_retained_history'],len(history))
                for history in state['frames_tracked_per_obj'].values():
                    for old in list(history):
                        if old<fi-lookback+1:del history[old]
                metrics['rss_peak_sampled_bytes']=max(metrics.get('rss_peak_sampled_bytes',0),psutil.Process().memory_info().rss)
                if fi==0:metrics['first_mask_seconds']=time.perf_counter()-start
                (out/'progress.json').write_text(json.dumps({'frames_done':fi+1,'total':len(frames),'elapsed_seconds':time.perf_counter()-start}),encoding='utf-8')
    finally:
        module.load_video_frames=old_loader
        if decoder:decoder.close()
    if request.device=='cuda':
        torch.cuda.synchronize();metrics.update(gpu_name=torch.cuda.get_device_name(0),peak_cuda_allocated_bytes=torch.cuda.max_memory_allocated(),peak_cuda_reserved_bytes=torch.cuda.max_memory_reserved())
    metrics['total_seconds']=time.perf_counter()-start;metrics['frames']=len(frames)
    metrics['end_to_end_fps']=len(frames)/metrics['total_seconds']
    metrics['propagation_fps']=max(0,len(frames)-1)/max(.001,metrics['total_seconds']-metrics['first_mask_seconds'])
    evidence=Evidence(evidence_id=payload['evidence_id'],request=request,source_width=sw,source_height=sh,mask_width=w,mask_height=h,still=still,provider_fingerprint=payload['fingerprint'],objects=objects,metrics=metrics,limitations=['Prompt semantics are user/visual-agent supplied, not text-prompt detection.','Fine-edge matting is frame-conditioned; temporal diagnostics can request adjustment.','No identity reacquisition after a loss without a new prompt.','Alpha supports same-source occlusion, not foreground color decontamination for background replacement.','Forward-only bounded propagation; reverse/corrected history requires a new evidence request.'])
    if content_sha256(source)!=request.source_sha256:raise RuntimeError('Source changed during inference')
    (out/'evidence.json').write_text(evidence.model_dump_json(indent=2),encoding='utf-8')
    print(json.dumps(metrics),flush=True)

if __name__=='__main__':
    run(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')))
