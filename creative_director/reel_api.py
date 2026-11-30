"""Install the sequence branch on the existing Creative Director router."""
import os,re,uuid
from pathlib import Path
from fastapi import UploadFile,File,Form
from fastapi.responses import FileResponse,JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from color_vnext.contracts import Strict
from .reel_contracts import ReelRequest,ReelProposal,ReelApply
from .finish_contracts import FinishRequest,FinishProposal,FinishRender,FinishSelections
from .editorial_session import PacketRequest,StoryRequest,ScoreRequest,WindowRequest
from .style_contracts import StyleRequest,StyleCompile,StylePreference,StyleReset
from project_manager import PersistenceError
from editing_core.write_safety import persistence_response

class Revision(Strict):
    expected_revision:int=Field(ge=1)

def install(router,director):
    def service():return director.reels
    def perform(fn):
        try:
            with service().lock:return fn()
        except PersistenceError as exc:
            return persistence_response(exc)
        except (ValueError,OSError,RuntimeError,KeyError,IndexError) as exc:
            text=str(exc);return JSONResponse(status_code=409 if 'Stale' in text or 'changed' in text else 400,content={'error':text[:2000]})
    @router.get('/reels/capabilities')
    def capabilities():return service().capabilities()
    @router.get('/reels/styles/catalogue')
    def style_catalogue():
        from .style_library import catalogue
        return perform(catalogue)
    @router.post('/reels/{rid}/styles/recommend')
    def style_recommend(rid:str,request:StyleRequest):return perform(lambda:service().style_recommend(rid,request))
    @router.post('/reels/{rid}/styles/propose')
    def style_propose(rid:str,request:StyleCompile):return perform(lambda:service().style_propose(rid,request))
    @router.post('/reels/{rid}/styles/preference')
    def style_preference(rid:str,request:StylePreference):return perform(lambda:service().style_preference(rid,request))
    @router.post('/reels/{rid}/styles/reset-preference')
    def style_reset(rid:str,request:StyleReset):return perform(lambda:service().style_reset(rid,request))
    @router.post('/reels/import')
    async def import_file(file:UploadFile=File(...),kind:str=Form('video'),expected_revision:int=Form(...)):
        if director.manager.get_state()['revision']!=expected_revision:return JSONResponse(status_code=409,content={'error':'Stale project revision'})
        allowed={'video':{'.mp4','.mov','.webm','.mkv','.avi'},'image':{'.jpg','.jpeg','.png','.webp','.bmp'},'music':{'.mp3','.wav','.m4a','.aac','.flac','.ogg'}}
        name=Path(file.filename or '').name;ext=Path(name).suffix.lower()
        if kind not in allowed or ext not in allowed[kind]:return JSONResponse(status_code=400,content={'error':'Unsupported media kind or extension'})
        directory=Path('uploads').resolve();directory.mkdir(parents=True,exist_ok=True)
        stem=re.sub(r'[^\w-]','_',Path(name).stem)[:80] or 'source';target=directory/(stem+'_'+uuid.uuid4().hex[:12]+ext);temp=target.with_suffix('.upload')
        size=0
        try:
            with temp.open('wb') as f:
                while chunk:=await file.read(1024*1024):
                    size+=len(chunk)
                    if size>600*1024*1024:raise ValueError('Bounded import limit is 600 MB per source')
                    f.write(chunk)
            if not size:raise ValueError('Empty media import')
            os.replace(temp,target)
            assets=await run_in_threadpool(service().register,['uploads/'+target.name],kind)
            assets[0]['original_name']=name
            return {'source_uri':'uploads/'+target.name,'asset':assets[0],'project_changed':False}
        except (ValueError,OSError,RuntimeError) as exc:
            temp.unlink(missing_ok=True);target.unlink(missing_ok=True)
            return JSONResponse(status_code=422,content={'error':str(exc)[:1500],'project_changed':False})
        finally:await file.close()
    @router.post('/reels')
    def create(request:ReelRequest):return perform(lambda:service().create(request))
    @router.post('/reels/finish')
    def finish(request:FinishRequest):return perform(lambda:service().finish_create(request))
    @router.post('/reels/{rid}/finish-propose')
    def finish_propose(rid:str,request:FinishProposal):return perform(lambda:service().finish_propose(rid,request))
    @router.post('/reels/{rid}/finish-render')
    def finish_render(rid:str,request:FinishRender):return perform(lambda:service().finish_render(rid,request))
    @router.post('/reels/{rid}/finish-select')
    def finish_select(rid:str,request:FinishSelections):return perform(lambda:service().finish_select(rid,request))
    @router.get('/reels/{rid}/design-images/{iid}')
    def design_image(rid:str,iid:str):return perform(lambda:FileResponse(service().design_media(rid,iid),media_type='image/png',headers={'Cache-Control':'no-store'}))
    @router.get('/reels/{rid}')
    def inspect(rid:str):return perform(lambda:service().public(service().load(rid)))
    @router.post('/reels/{rid}/source-packet')
    def source_packet(rid:str,request:PacketRequest):return perform(lambda:service().editorial_packet(rid,request))
    @router.post('/reels/{rid}/story-prepare')
    def story_prepare(rid:str,request:StoryRequest):return perform(lambda:service().editorial_prepare(rid,request))
    @router.post('/reels/{rid}/motion-score')
    def motion_score(rid:str,request:ScoreRequest):return perform(lambda:service().editorial_score(rid,request))
    @router.post('/reels/{rid}/local-preview')
    def local_preview(rid:str,request:WindowRequest):return perform(lambda:service().editorial_window(rid,request))
    @router.post('/reels/{rid}/editorial-render')
    def editorial_render(rid:str,request:Revision):return perform(lambda:service().editorial_render(rid,request.expected_revision))
    @router.get('/reels/{rid}/packets/{pid}/images/{iid}')
    def packet_image(rid:str,pid:str,iid:str):return perform(lambda:FileResponse(service().editorial_media(rid,'packet',pid,iid),media_type='image/png'))
    @router.get('/reels/{rid}/windows/{number}')
    def window_video(rid:str,number:str):return perform(lambda:FileResponse(service().editorial_media(rid,'window',number),media_type='video/mp4'))
    @router.get('/reels/{rid}/sources/{media_id}')
    def source_video(rid:str,media_id:str):
        def source():
            from editing_core.media import resolve_canonical_media
            from editing_core.provenance import content_sha256
            run=service().load(rid)
            asset=next((a for a in run['sources'] if a['media_id']==media_id),None)
            if not asset or run['phase']=='cancelled':raise ValueError('Unregistered source')
            path=resolve_canonical_media(asset['resolver_uri'])
            if content_sha256(path)!=asset['fingerprint']:raise ValueError('Source bytes changed')
            return FileResponse(path,media_type='video/mp4')
        return perform(source)
    @router.post('/reels/{rid}/propose')
    def propose(rid:str,request:ReelProposal):return perform(lambda:service().propose(rid,request))
    @router.post('/reels/{rid}/apply')
    def apply(rid:str,request:ReelApply):return perform(lambda:service().apply(rid,request))
    @router.post('/reels/{rid}/export')
    def export(rid:str,request:Revision):return perform(lambda:service().export(rid,request.expected_revision))
    @router.post('/reels/{rid}/cancel')
    def cancel(rid:str,request:Revision):return perform(lambda:service().cancel(rid,request.expected_revision))
    @router.get('/reels/{rid}/images/{iid}')
    def image(rid:str,iid:str,version:int=0):return perform(lambda:FileResponse(service().media(rid,None,version,iid),media_type='image/png',headers={'Cache-Control':'no-store'}))
    @router.get('/reels/{rid}/videos/{number}/{label}')
    def video(rid:str,number:int,label:str):return perform(lambda:FileResponse(service().media(rid,label,number),media_type='video/mp4',headers={'Cache-Control':'no-store'}))
