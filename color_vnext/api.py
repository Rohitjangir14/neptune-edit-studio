"""Attached-agent protocol. No implicit apply, provider call or model download."""
from pathlib import Path
from fastapi import APIRouter,UploadFile,File,Form
from fastapi.responses import JSONResponse,FileResponse,Response
from pydantic import Field
from .contracts import Strict,Observation,Direction,Critique
from .analysis import analyze
from .director import candidate,load_candidate,repair,plan
from .matching import match
from .reference import ReferenceReview,ingest,adapt
from editing_core.media import resolve_canonical_media
from .progression import ProgressionRequest

class Revision(Strict):
    expected_revision:int=Field(ge=1)
class CandidateRequest(Revision):
    clip_id:str=Field(min_length=1,max_length=200)
    observation:Observation
    direction:Direction
class MusicContextRequest(Revision):
    item_id:str|None=Field(default=None,max_length=200)
class Selection(Strict):
    candidate_key:str=Field(pattern=r'^[a-f0-9]{64}$')
    critique:Critique
class RepairRequest(Revision):
    selection:Selection
class PlanRequest(Revision):
    selections:list[Selection]=Field(min_length=1,max_length=64)
class MatchRequest(Revision):
    candidates:list[str]=Field(min_length=2,max_length=24)
class MotionRequest(Revision):
    candidate_key:str=Field(pattern=r'^[a-f0-9]{64}$')
    max_side:int=Field(default=640,ge=240,le=1080)
class ReferenceRequest(Revision):
    candidate_key:str=Field(pattern=r'^[a-f0-9]{64}$')
    review:ReferenceReview

def create_router(manager,root='data/color_vnext',resolve=resolve_canonical_media):
    router=APIRouter(prefix='/api/color-vnext');root=Path(root).resolve()
    from creative_director.sequence_templates import SequenceRequest,SequenceChoice,SequenceApply,SequenceReviews
    from typography_intelligence.evidence import EvidenceStore
    sequences=SequenceReviews(manager,EvidenceStore(root/'sequence_type_jobs'),lambda:runtime(),root)
    def sequence_result(operation):
        try:return operation()
        except (ValueError,OSError,KeyError,RuntimeError) as exc:return JSONResponse(status_code=400,content={'error':str(exc),'applied':False})
    @router.post('/sequence-templates/inspect')
    def inspect_sequence_template(request:SequenceRequest):return sequence_result(lambda:sequences.inspect(request))
    @router.post('/sequence-templates/propose')
    def propose_sequence_template(request:SequenceRequest):return sequence_result(lambda:sequences.propose(request))
    @router.get('/sequence-templates/inspections/{key}/frames/{index}')
    def sequence_layout_frame(key:str,index:int):return sequence_result(lambda:FileResponse(sequences.inspection_image(key,index),media_type='image/png',headers={'Cache-Control':'no-store'}))
    @router.post('/sequence-templates/motion-preview')
    def preview_sequence_template(request:SequenceChoice):return sequence_result(lambda:sequences.preview(request.proposal_id))
    @router.post('/sequence-templates/apply')
    def apply_sequence_template(request:SequenceApply):return sequence_result(lambda:sequences.apply(request.proposal_id,request.movie_id,request.full_motion_reviewed))
    @router.post('/sequence-templates/discard')
    def discard_sequence_template(request:SequenceChoice):return sequences.discard(request.proposal_id)
    @router.get('/template-library/{template_id}/source-example')
    def template_source_example(template_id:str,expected_revision:int,library_sha:str,video_sha:str,clip_id:str,evidence_key:str,sample:int=0,assumed_sdr:bool=False,bypass:bool=False):
        from .template_previews import source_example
        try:
            state=manager.get_state()
            if state['revision']!=expected_revision:return JSONResponse(status_code=409,content={'error':'Stale project revision; inspect current source frames'})
            result=source_example(state,root,resolve,template_id,library_sha,video_sha,clip_id,evidence_key,sample,assumed_sdr,bypass)
            if manager.get_state()!=state:return JSONResponse(status_code=409,content={'error':'Project changed during comparison'})
            return Response(result,media_type='image/png',headers={'Cache-Control':'no-store','X-Neptune-Example':'actual-source-sample-not-approved-edit'})
        except (ValueError,OSError,KeyError,TypeError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/template-library')
    def template_catalogue():
        from .template_library import catalogue
        try:return catalogue()
        except (ValueError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/template-library/{template_id}/example')
    def template_example(template_id:str,bypass:bool=False):
        from .template_library import catalogue,example
        try:return Response(example(template_id,bypass),media_type='image/png',headers={'Cache-Control':'no-store','X-Neptune-Example':'authored-reference-not-footage','X-Neptune-Library':catalogue()['fingerprint']})
        except (ValueError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/template-library/{template_id}/movie')
    def template_movie(template_id:str):
        from .template_library import example_movie
        try:return FileResponse(example_movie(template_id),media_type='video/mp4',headers={'Cache-Control':'no-store'})
        except (ValueError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    def runtime():
        from performance_pipeline.runtime import shared_runtime
        return shared_runtime()
    def run(request,fn):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:
            result=fn(state)
            if manager.get_state()['revision']!=request.expected_revision:return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,OSError,RuntimeError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/capabilities')
    def capabilities():
        return {'look_development':'sdr-look-development-1','finish_modes':['natural_professional','creative_cinematic'],'version':'perceptual-color-vnext-1','semantic_provider':'attached_visual_agent_or_user','unattended_local_vision_model':False,'network_on_render':False,'workflow':['analyze','inspect source samples','candidates','inspect rendered candidates','repair if needed','plan','canonical apply'],
                'source_support':'Verified/explicitly assumed SDR; unsupported RAW/log/HDR abstains','critic':'technical measurements plus required pixel-bound visual judgement','gpu':'inspect performance telemetry; optional bloom uses CPU spatial processing; NVENC is encoding only','status':'development_human_review_pending','reference_image':'reviewed descriptor-assisted SDR character proposals','reference_video':False,'precise_face_beauty':False,'person_presence':'requires existing reviewed person mask and face/skin source patches'}
    @router.post('/reference-image')
    async def reference_image(file:UploadFile=File(...),assumed_sdr:bool=Form(False)):
        try:
            data=await file.read(10*1024*1024+1)
            return ingest(data,root,assumed_sdr=assumed_sdr)
        except (ValueError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
        finally:await file.close()
    @router.post('/reference-candidate')
    def reference_candidate(request:ReferenceRequest):
        return run(request,lambda state:adapt(state,load_candidate(request.candidate_key,root),request.review,root,resolve))
    @router.post('/analyze')
    def analysis(request:Revision):return run(request,lambda state:analyze(state,root,resolve))
    @router.post('/music-context')
    def music_context(request:MusicContextRequest):
        from .progression import music_context as context
        return run(request,lambda state:context(state,root/'audio',resolve,request.item_id))
    @router.post('/progression')
    def progression(request:ProgressionRequest):
        from .progression import compile_progression
        return run(request,lambda state:compile_progression(state,request,resolve))
    @router.post('/candidates')
    def candidates(request:CandidateRequest):
        def work(state):
            evidence=analyze(state,root,resolve)
            shot=next((s for s in evidence['shots'] if request.clip_id in s['clip_ids']),None)
            if shot is None:raise ValueError('Color target is not in the video timeline')
            return candidate(state,shot,request.observation,request.direction,root,resolve)
        return run(request,work)
    @router.post('/repair')
    def repairs(request:RepairRequest):
        return run(request,lambda state:repair(state,load_candidate(request.selection.candidate_key,root),request.selection.critique,root,resolve))
    @router.post('/match')
    def matches(request:MatchRequest):
        return run(request,lambda state:match(state,[load_candidate(k,root) for k in request.candidates],root,resolve))
    @router.post('/plan')
    def plans(request:PlanRequest):
        return run(request,lambda state:plan(state,[s.model_dump(mode='json') for s in request.selections],root,resolve))
    @router.post('/motion-review')
    def motion(request:MotionRequest):
        from .review import pending_state
        def work(state):
            c=load_candidate(request.candidate_key,root);preview,proposal=pending_state(state,c)
            return runtime().submit(preview,lambda:manager.get_state()['revision'],max_side=request.max_side)
        return run(request,work)
    @router.get('/motion-review/{job_id}')
    def motion_status(job_id:str):
        from .review import receipt
        from editing_core.timebase import output_frame_count
        try:
            rt=runtime();status=rt.status(job_id);snapshot=rt.artifact_snapshot(job_id)
            if manager.get_state()['revision']!=snapshot['revision'] or not rt.valid_media(snapshot):
                rt.cancel(job_id);return JSONResponse(status_code=409,content={'error':'stale_color_review'})
            if status['phase']=='completed':
                import cv2
                path=rt.root/'jobs'/job_id/status['files']['video'];cap=cv2.VideoCapture(str(path));count=int(cap.get(cv2.CAP_PROP_FRAME_COUNT));w=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH));h=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT));cap.release()
                tl=snapshot['timeline']
                if count!=output_frame_count(tl.duration_us,tl.fps_num,tl.fps_den):raise ValueError('Motion review frame count mismatch')
                c=load_candidate(snapshot['state']['color_candidate_review']['candidate_key'],root)
                status['receipt']=receipt(c,path,root,frame_count=count,width=w,height=h,allowed_root=rt.root)
            return status
        except (KeyError,ValueError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/motion-review/{job_id}/video')
    def motion_video(job_id:str):
        status=motion_status(job_id)
        if isinstance(status,JSONResponse):return status
        if 'receipt' not in status:return JSONResponse(status_code=404,content={'error':'motion_review_not_ready'})
        return FileResponse(status['receipt']['video'],media_type='video/mp4')
    @router.get('/files/{kind}/{key}/{name}')
    def files(kind:str,key:str,name:str):
        if kind not in ('analysis','candidates','references') or len(key)!=64 or any(c not in '0123456789abcdef' for c in key) or Path(name).name!=name or not name.endswith('.png'):
            return JSONResponse(status_code=400,content={'error':'invalid_color_file'})
        path=root/kind/key/name
        if not path.is_file() or not path.resolve().is_relative_to(root):return JSONResponse(status_code=404,content={'error':'missing_color_file'})
        return FileResponse(path,media_type='image/png')
    return router
