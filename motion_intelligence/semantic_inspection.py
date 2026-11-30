"""Bounded visual escalation and immutable semantic evidence storage.

No cloud SDK or model-name dependency. Attached agents consume prepared jobs;
registered image-capable adapters can implement inspect(packet, images).
"""
from pathlib import Path
from fractions import Fraction
import json,re,time,threading
from typing import Protocol

class ImageInspectionProvider(Protocol):
    provider_id: str
    supports_images: bool
    def inspect(self, packet: dict, images: dict[str, bytes]) -> dict: ...

import cv2
import numpy as np
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import content_sha256,object_sha256,save_manifest
from editing_core.media import resolve_canonical_media
from editing_core.rendering import TimelineFrameReader
from editing_core.timebase import output_frame_time_us
from .action_evidence import logical_shots
from .analysis import flow_pair
from .semantic_schema import SemanticResponse,OBSERVER_PROMPT

POLICY='semantic-inspection-v1'
PROMPT_VERSION='observations-only-v1'
_ID=re.compile(r'^[a-f0-9]{64}$')
_FRAME=re.compile(r'^f_[a-f0-9]{20}$')
_LOCK=threading.RLock()


def visual_identity(timeline,left,right):
    clips=left['clips']+right['clips'];ids={c.media_id for c in clips}
    return {'policy':POLICY,'prompt_version':PROMPT_VERSION,'clips':[c.model_dump(mode='json') for c in clips],
            'sources':{i:content_sha256(resolve_canonical_media(timeline.media[i].resolver_uri)) for i in sorted(ids)},
            'output':timeline.output_settings,'fps':[timeline.fps_num,timeline.fps_den],
            'composition':timeline.composition.model_dump(mode='json'),'muted':timeline.track('video').muted}


def sampled_time(timeline,shot,requested):
    start,end=shot['clips'][0].timeline_start_us,shot['clips'][-1].timeline_end_us
    # Compare against authoritative rounded output timestamps, not floating FPS.
    den=1000000*timeline.fps_den
    lo=start*timeline.fps_num//den
    while output_frame_time_us(lo,timeline.fps_num,timeline.fps_den)<start:lo+=1
    hi=end*timeline.fps_num//den
    while output_frame_time_us(hi,timeline.fps_num,timeline.fps_den)>=end:hi-=1
    if hi<lo:raise ValueError('Shot has no output frame for inspection')
    index=min(hi,max(lo,round(Fraction(round(requested)*timeline.fps_num,den))))
    return output_frame_time_us(index,timeline.fps_num,timeline.fps_den)



def shot_times(timeline,shot,side,dense=False):
    start,end=shot['clips'][0].timeline_start_us,shot['clips'][-1].timeline_end_us
    context=[start+(end-start)*.25,start+(end-start)*.6]
    edge=[end-550000,end-250000,end-1] if side=='left' else [start,start+250000,start+550000]
    if dense:edge += [end-400000,end-125000] if side=='left' else [start+125000,start+400000]
    return sorted({sampled_time(timeline,shot,x) for x in context+edge})


class InspectionStore:
    def __init__(self,root='data/semantic_inspection'):
        self.root=Path(root)
    def directory(self,packet_id):
        if not _ID.fullmatch(packet_id):raise ValueError('Invalid inspection ID')
        return self.root/'jobs'/packet_id
    def packet(self,packet_id):
        value=json.loads((self.directory(packet_id)/'packet.json').read_text(encoding='utf-8'))
        signature=value.pop('packet_id')
        if object_sha256(value)!=signature or signature!=packet_id:raise ValueError('Inspection manifest changed')
        value['packet_id']=signature
        return value
    def image(self,packet_id,frame_id):
        if not _FRAME.fullmatch(frame_id):raise ValueError('Invalid evidence frame ID')
        packet=self.packet(packet_id);frame=next((f for f in packet['frames'] if f['frame_id']==frame_id),None)
        if frame is None:raise ValueError('Unknown evidence frame')
        path=self.directory(packet_id)/(frame_id+'.jpg')
        if content_sha256(path)!=frame['sha256']:raise ValueError('Evidence image changed')
        return path
    def response(self,packet_id):
        path=self.directory(packet_id)/'response.json'
        if not path.exists():return None
        result=json.loads(path.read_text(encoding='utf-8'));seal=result.pop('receipt_sha256')
        if object_sha256(result)!=seal:raise ValueError('Semantic receipt changed')
        response=SemanticResponse.model_validate(result['response'])
        if response.packet_id!=packet_id or object_sha256(response.model_dump(mode='json'))!=result['response_sha256']:raise ValueError('Invalid cached observation')
        return {**result,'receipt_sha256':seal}
    def submit(self,response):
        response=SemanticResponse.model_validate(response)
        with _LOCK:
            packet=self.packet(response.packet_id)
            if response.provider_id!=packet['provider_id']:raise ValueError('Response came from a different provider slot')
            frames={f['frame_id']:f for f in packet['frames']}
            gates=[]
            for finding in response.findings:
                if any(i not in frames for i in finding.frame_ids):raise ValueError('Finding cites evidence outside the packet')
                sides={frames[i]['side'] for i in finding.frame_ids}
                if finding.side=='both' and finding.epistemic!='UNRESOLVED' and sides!={'left','right'}:raise ValueError('Cross-shot finding requires evidence from both sides')
                if finding.side!='both' and any(s!=finding.side for s in sides):raise ValueError('Finding side does not match its evidence')
                if finding.kind in ('action_developing','action_apex','action_resolving','foreground_obstruction','camera_reframe') and finding.epistemic=='OBSERVED' and len(finding.frame_ids)<2:
                    raise ValueError('Temporal observation needs multiple timestamped frames')
                # Evidence cannot prove cross-shot identity, action causality or an exact apex between samples.
                operative=finding.epistemic=='OBSERVED' and finding.confidence>=.8 and finding.kind not in ('action_continuation','interaction','pose_rhyme','unknown')
                gates.append({'finding_id':finding.finding_id,'operative':operative,'reason':'Referenced observed evidence' if operative else 'Inference, uncertainty, low confidence or unsupported semantic certainty; cannot drive an edit'})
                for i in finding.frame_ids:self.image(response.packet_id,i)
            value={'response':response.model_dump(mode='json'),'gates':gates,'response_sha256':object_sha256(response.model_dump(mode='json'))}
            value['receipt_sha256']=object_sha256(value)
            old=self.response(response.packet_id)
            if old:
                if old['response_sha256']!=value['response_sha256']:raise ValueError('Completed observation is immutable; request a new provider/prompt/refinement version')
                return old
            save_manifest(self.directory(response.packet_id)/'response.json',value)
            return value

    def prepare(self,state,*,max_jobs=3,provider_id='attached_agent',dense=False,exclude_packet_ids=()):
        if not 1<=max_jobs<=8:raise ValueError('Inspection budget must be 1..8 jobs')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',provider_id):raise ValueError('Invalid provider ID')
        start_clock=time.perf_counter();timeline=legacy_state_to_timeline(state);shots=logical_shots(timeline)
        if timeline.track('video').muted or timeline.track('video').locked:return {'status':'protected','jobs':[],'revision':state['revision']}
        output=timeline.output_settings;w=int(output.get('width',360));h=int(output.get('height',640));factor=192/max(w,h)
        reader=TimelineFrameReader(timeline,resolve_canonical_media,max(32,round(w*factor)),max(32,round(h*factor)))
        candidates=[];local=[]
        try:
            for left,right in zip(shots,shots[1:]):
                a,b=left['clips'][-1],right['clips'][0];cut=b.timeline_start_us
                if a.timeline_end_us!=cut or any(c.locked for c in left['clips']+right['clips']):
                    local.append({'cut_us':cut,'reason':'Gap or protected shot; no semantic spend','decision':'preserve'});continue
                if any(e.from_item_id==a.item_id or e.to_item_id==b.item_id for e in timeline.composition.transitions):
                    local.append({'cut_us':cut,'reason':'Existing transition decision protected','decision':'preserve'});continue
                identity=visual_identity(timeline,left,right);request_key=object_sha256({'identity':identity,'provider':provider_id,'dense':dense})
                index=self.root/'indexes'/(request_key+'.json')
                if index.exists():
                    packet=self.packet(json.loads(index.read_text())['packet_id']);metric=packet['local_evidence']
                    valid=all((left if f['side']=='left' else right)['clips'][0].timeline_start_us<=f['timeline_us']<(left if f['side']=='left' else right)['clips'][-1].timeline_end_us for f in packet['frames'])
                    if valid:
                        candidates.append((metric['priority'],cut,left,right,identity,request_key,packet));local.append(metric);continue
                times=[sampled_time(timeline,left,cut-250000),sampled_time(timeline,left,cut-1),sampled_time(timeline,right,cut),sampled_time(timeline,right,cut+250000)]
                frames=[reader.read(t) for t in times]
                lf=flow_pair(frames[0],frames[1],max(1,times[1]-times[0])/1e6);rf=flow_pair(frames[2],frames[3],max(1,times[3]-times[2])/1e6)
                jump=float(np.abs(frames[1].astype(float)-frames[2]).mean()/255)
                contiguous=a.media_id==b.media_id and a.source_out_us==b.source_in_us and a.transform==b.transform
                if contiguous and jump<.04:
                    local.append({'cut_us':cut,'decision':'preserve','reason':'Continuous source mapping and small boundary discontinuity; no visual intervention justified','pixel_jump':jump});continue
                metric={'cut_us':cut,'pixel_jump':jump,'left_flow':lf,'right_flow':rf,'semantic_certainty':'UNRESOLVED',
                        'reason':'Motion does not establish gesture, expression, payoff or cross-shot meaning','priority':jump+.1*(1-min(lf['coherence'],rf['coherence']))}
                local.append(metric);candidates.append((metric['priority'],cut,left,right,identity,request_key,None))
        finally:reader.release()
        if len(exclude_packet_ids)>1000 or any(not _ID.fullmatch(i) for i in exclude_packet_ids):raise ValueError('Invalid completed packet exclusions')
        available=[c for c in candidates if c[-1] is None or c[-1]['packet_id'] not in exclude_packet_ids]
        selected=sorted(available,key=lambda x:(-x[0],x[1]))[:max_jobs];jobs=[]
        factor=512/max(w,h);reader=None
        try:
            for priority,cut,left,right,identity,key,cached in selected:
                packet=cached
                if packet is None:
                    if reader is None:reader=TimelineFrameReader(timeline,resolve_canonical_media,max(32,round(w*factor)),max(32,round(h*factor)))
                    descriptors=[];images={};sheet_rows=[]
                    for side,shot in [('left',left),('right',right)]:
                        row=[]
                        for t in shot_times(timeline,shot,side,dense):
                            frame=reader.read(t);ok,encoded=cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,85])
                            if not ok:raise RuntimeError('Could not encode visual evidence')
                            raw=encoded.tobytes();import hashlib
                            sha=hashlib.sha256(raw).hexdigest();fid='f_'+object_sha256({'side':side,'t':t,'image':sha})[:20]
                            descriptors.append({'frame_id':fid,'side':side,'timeline_us':t,'source':timeline.map_output_to_source(t),'sha256':sha,'bytes':len(raw),'width':frame.shape[1],'height':frame.shape[0]});images[fid]=raw
                            thumb=cv2.resize(frame,(180,round(180*h/w)));thumb=cv2.copyMakeBorder(thumb,32,0,0,0,cv2.BORDER_CONSTANT,value=(20,20,20));cv2.putText(thumb,f'{side[0]} {t/1e6:.3f}s',(3,13),0,.4,(255,255,255),1);cv2.putText(thumb,fid[2:10],(3,27),0,.35,(255,255,255),1);row.append(thumb)
                        sheet_rows.append(row)
                    metric=next(m for m in local if m['cut_us']==cut)
                    payload={'policy':POLICY,'prompt_version':PROMPT_VERSION,'provider_id':provider_id,'visual_identity':identity,'cut_us':cut,
                             'left_shot':left['id'],'right_shot':right['id'],'left_last_clip':left['clips'][-1].item_id,'right_first_clip':right['clips'][0].item_id,
                             'frames':descriptors,'local_evidence':metric,'observer_prompt':OBSERVER_PROMPT,'dense':dense,
                             'response_schema':SemanticResponse.model_json_schema()}
                    pid=object_sha256(payload);packet={**payload,'packet_id':pid};directory=self.directory(pid);directory.mkdir(parents=True,exist_ok=True)
                    with _LOCK:
                        for fid,raw in images.items():
                            path=directory/(fid+'.jpg')
                            if path.exists() and content_sha256(path)!=next(d['sha256'] for d in descriptors if d['frame_id']==fid):raise ValueError('Immutable image collision')
                            if not path.exists():path.write_bytes(raw)
                        width=max(len(row) for row in sheet_rows)
                        sheet=np.concatenate([np.concatenate(row+[np.zeros_like(row[0])]*(width-len(row)),axis=1) for row in sheet_rows],axis=0)
                        cv2.imwrite(str(directory/'contact.jpg'),sheet)
                        save_manifest(directory/'packet.json',packet);save_manifest(self.root/'indexes'/(key+'.json'),{'packet_id':pid})
                response=self.response(packet['packet_id']);jobs.append({'packet_id':packet['packet_id'],'cut_us':cut,'status':'complete' if response else 'needs_model_inspection',
                    'packet_path':str(self.directory(packet['packet_id'])/'packet.json'),'contact_path':str(self.directory(packet['packet_id'])/'contact.jpg'),
                    'frame_count':len(packet['frames']),'image_bytes':sum(f['bytes'] for f in packet['frames']),'cache_hit':cached is not None})
        finally:
            if reader:reader.release()
        return {'status':'prepared','revision':state['revision'],'provider_id':provider_id,'jobs':jobs,'local_decisions':local,'eligible_boundaries':len(candidates),
                'deferred_boundaries':max(0,len(available)-len(selected)),'wall_seconds':time.perf_counter()-start_clock,'raw_video_transmitted':False}

    def require_current(self,state,packet):
        timeline=legacy_state_to_timeline(state);shots=logical_shots(timeline)
        if timeline.track('video').locked or timeline.track('video').muted:raise ValueError('Visual track is protected')
        pair=next(((a,b) for a,b in zip(shots,shots[1:]) if a['id']==packet['left_shot'] and b['id']==packet['right_shot']),None)
        if not pair or visual_identity(timeline,*pair)!=packet['visual_identity']:raise ValueError('Stale visual packet: source, timing, framing, composition or protection changed')
        for f in packet['frames']:
            shot=pair[0] if f['side']=='left' else pair[1]
            if not shot['clips'][0].timeline_start_us<=f['timeline_us']<shot['clips'][-1].timeline_end_us or f['source']!=timeline.map_output_to_source(f['timeline_us']):raise ValueError('Evidence timestamp/source is outside its shot')
            self.image(packet['packet_id'],f['frame_id'])
        return timeline

    def run_provider(self,state,packet_id,provider):
        packet=self.packet(packet_id);self.require_current(state,packet)
        if not getattr(provider,'supports_images',False):raise ValueError('Provider must support image input')
        if provider.provider_id!=packet['provider_id']:raise ValueError('Provider does not match request')
        old=self.response(packet_id)
        if old:return old
        # Adapter sees only bounded images and source metadata, not a project manager.
        images={f['frame_id']:self.image(packet_id,f['frame_id']).read_bytes() for f in packet['frames']}
        response=SemanticResponse.model_validate(provider.inspect(packet,images))
        if response.packet_id!=packet_id:raise ValueError('Provider returned a response for another packet')
        return self.submit(response)
