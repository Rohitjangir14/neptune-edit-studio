"""Editorial tools on the existing ReelSession authority and worker supervisor."""
import copy,threading,uuid
from pathlib import Path
from pydantic import Field
from color_vnext.contracts import Strict
from editing_core.provenance import content_sha256,object_sha256

class PacketRequest(Strict):
    expected_revision:int=Field(ge=1)
    packet:dict
class StoryRequest(Strict):
    expected_revision:int=Field(ge=1)
    story:dict
class ScoreRequest(Strict):
    expected_revision:int=Field(ge=1)
    scores:list[dict]=Field(default_factory=list,max_length=6)
class WindowRequest(Strict):
    expected_revision:int=Field(ge=1)
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    max_side:int=Field(default=640,ge=240,le=1080)
    include_audio:bool=False

class EditorialSession:
    def editorial_start(self,run,stage,extra=None):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        rid=run['id'];directory=self.directory(rid)/(stage+'_'+uuid.uuid4().hex[:12])
        job={'stage':stage,'directory':str(directory),'state':run['state'],'request':run['request'],'sources':run['sources'],
             'analysis_cache':str(self.root/'source_analysis'),'audio_cache':str(self.root/'audio_analysis'),
             'runtime_root':str(self.root/'runtime'),'packet_root':str(self.root/'source_packets'),
             'proposal':run.get('proposal'),'profiles':run.get('profiles'),'prepared':run.get('prepared'),**(extra or {})}
        def work():
            try:
                result=self.supervised(job,rid)
                with self.lock:
                    current=self.load(rid)
                    if current['phase'] in ('cancelled','cancel_requested','interrupted'):return
                    self.fresh(current)
                    if stage=='editorial_packet':
                        current.setdefault('packets',{})[result['packet_id']]=result;current['phase']='evidence_ready'
                    elif stage=='editorial_prepare':
                        current.update(prepared=result,phase='editorial_ready');current.pop('graphic_review',None)
                    elif stage=='editorial_score':
                        if result['accepted']:
                            current['prepared']=result['prepared']
                        current.update(graphic_review=result['review'],phase='editorial_ready')
                    elif stage=='editorial_window':
                        current.setdefault('windows',[]).append({**result,'directory':str(directory)})
                        current['phase']='editorial_ready'
                    elif stage=='editorial_render':
                        number=len(current['versions'])+1;draft={**result,'number':number,'directory':str(directory)}
                        draft['receipt_sha256']=object_sha256({'plan':draft['plan'],'videos':draft['video_hashes'],'revision':current['request']['expected_revision'],'implementation':current['implementation']})
                        current['versions'].append(draft);current.update(draft=draft,phase='draft_ready')
                    self.save(current)
            except Exception as exc:
                with self.lock:
                    current=self.load(rid)
                    if current['phase'] not in ('cancelled','cancel_requested','interrupted'):current.update(phase='failed',error=str(exc)[:2000]);self.save(current)
            finally:self.worker_finished(rid)
        thread=threading.Thread(target=work,daemon=True)
        with self.lock:
            if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
            self.claim_owner();self.running[rid]=thread
            try:thread.start()
            except Exception:
                self.running.pop(rid,None);self.release_owner();run.update(phase='failed',error='Worker thread could not start');self.save(run);raise

    def editorial_packet(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        from .story_contracts import SourcePacketRequest
        p=PacketRequest.model_validate(payload);run=self.load(rid);self.fresh(run,p.expected_revision)
        if run.get('kind')=='finishing' or run['phase'] not in ('evidence_ready','editorial_ready','draft_ready'):raise ValueError('Prepare source evidence first')
        packet=SourcePacketRequest.model_validate(p.packet).model_dump(mode='json')
        if packet['media_id'] not in {s['media_id'] for s in run['sources']}:raise ValueError('Unknown registered source')
        run.update(phase='reviewing_sources');self.save(run);self.editorial_start(run,'editorial_packet',{'packet_request':packet});return self.public(run)

    def editorial_prepare(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        from .story_evidence import validate_story,load_packet
        p=StoryRequest.model_validate(payload);run=self.load(rid);self.fresh(run,p.expected_revision)
        if run.get('kind')=='finishing' or run['phase'] not in ('evidence_ready','editorial_ready','draft_ready'):raise ValueError('Review sources before constructing an edit')
        packets={k:load_packet(self.root/'source_packets',k) for k in run.get('packets',{})}
        validated=validate_story(p.story,run['sources'],packets)
        if not 5_000_000<=validated['total_duration_us']<=60_000_000 or any(s['end_us']-s['start_us']<500_000 for s in validated['shots']):raise ValueError('Bounded Reel supports five-to-sixty seconds with shots at least half a second')
        if len(run['versions'])>=2:raise ValueError('At most one justified full-render revision; use local proofs before rendering')
        if run['versions'] and len(validated['story'].get('revision_reason',''))<30:raise ValueError('A full-render revision requires rendered criticism')
        actor=validated['story']['actor']
        run.pop('prepared',None);run.pop('graphic_review',None)
        if run.get('windows'):run.setdefault('previous_windows',[]).extend(run.pop('windows'))
        run.update(editorial=validated,proposal={'expected_revision':p.expected_revision,'use_measured_proposal':False,'actor':actor,
                   'shots':validated['shots'],'rationale':validated['story']['concept'],'uncertainties':validated['story'].get('uncertainties',[]),'align_cuts':False},phase='preparing_edit')
        if run.get('export'):run.setdefault('previous_exports',[]).append({'export':run.pop('export'),'directory':run.pop('export_directory'),'receipt':run.pop('export_receipt',None)})
        self.save(run);self.editorial_start(run,'editorial_prepare');return self.public(run)

    def editorial_score(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        from .motion_score import MotionScore
        p=ScoreRequest.model_validate(payload);run=self.load(rid);self.fresh(run,p.expected_revision)
        if run['phase']!='editorial_ready' or not run.get('prepared'):raise ValueError('Prepare the editorial candidate first')
        scores=[MotionScore.model_validate(s).model_dump(mode='json') for s in p.scores]
        if len({s['group_id'] for s in scores})!=len(scores):raise ValueError('Duplicate graphic group identity')
        run['phase']='preflighting';self.save(run);self.editorial_start(run,'editorial_score',{'scores':scores});return self.public(run)

    def editorial_window(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        p=WindowRequest.model_validate(payload);run=self.load(rid);self.fresh(run,p.expected_revision)
        if run['phase']!='editorial_ready':raise ValueError('Prepared candidate required')
        run['phase']='local_preview';self.save(run);self.editorial_start(run,'editorial_window',{'window_request':p.model_dump(mode='json')});return self.public(run)

    def editorial_render(self,rid,revision):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        run=self.load(rid);self.fresh(run,revision)
        if run['phase']!='editorial_ready':raise ValueError('Prepared candidate required')
        if len(run['versions'])>=2:raise ValueError('Full-render revision allowance exhausted')
        if run['versions'] and len(run.get('editorial',{}).get('story',{}).get('revision_reason',''))<30:raise ValueError('Full-render revision requires criticism of the previous rendered result')
        if run.get('graphic_review') and not run['graphic_review']['accepted']:raise ValueError('Rejected graphics must be revised or explicitly omitted before full render')
        run['phase']='drafting';self.save(run);self.editorial_start(run,'editorial_render');return self.public(run)

    def editorial_media(self,rid,kind,key,iid=None):
        run=self.load(rid)
        if run['phase']=='cancelled':raise ValueError('Review cancelled')
        if kind=='packet':
            from .story_evidence import load_packet
            if key not in run.get('packets',{}):raise ValueError('Unregistered packet')
            p=load_packet(self.root/'source_packets',key);rows=p['frames']
            row=next((r for r in rows if r['id']==iid),None)
            if not row:raise ValueError('Unknown packet image')
            path=Path(row['path']);digest=row['sha256']
        elif kind=='window':
            if not key.isdecimal() or not 0<=int(key)<len(run.get('windows',[])):raise ValueError('Unknown local proof')
            row=run['windows'][int(key)];path=Path(row['video_file']);digest=row['window_sha256']
            if not path.resolve().is_relative_to(self.directory(rid).resolve()):raise ValueError('Invalid local proof path')
        else:raise ValueError('Unknown evidence kind')
        if content_sha256(path)!=digest:raise ValueError('Evidence bytes changed')
        return path

    def editorial_public(self,result,base):
        prepared=result.pop('prepared',None)
        if prepared:result['prepared_summary']={'plan_sha256':object_sha256(prepared['plan']),'score_layer_ids':prepared.get('score_layer_ids',[]),'wall_seconds':prepared.get('wall_seconds'),'scores':prepared.get('scores',[])}
        for key,packet in result.get('packets',{}).items():
            packet.pop('directory',None);packet.pop('images',None)
            for row in packet['frames']:
                row.pop('path',None);row['url']=base+'/packets/'+key+'/images/'+row['id']
        for n,row in enumerate(result.get('windows',[])):
            row.pop('directory',None);row.pop('video_file',None);row['url']=base+'/windows/'+str(n)
        review=result.get('graphic_review')
        if review:
            # Diagnostic paths are internal; real local/full movies carry motion proof.
            for p in review.get('groups',[]):
                for image in p.get('images',[]):image.pop('path',None)
        return result
