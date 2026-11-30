from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel,Field,ConfigDict
from .director import plan
class Request(BaseModel):
 model_config=ConfigDict(extra='forbid')
 expected_revision:int=Field(ge=1)
 intent:str=Field(default='',max_length=1500)
def create_router(manager):
 router=APIRouter(prefix='/api/sequence-color')
 @router.post('/plan')
 def create_plan(request:Request):
  state=manager.get_state()
  if state['revision']!=request.expected_revision:return JSONResponse(status_code=409,content={'error':'stale_revision'})
  try:return plan(state,intent=request.intent)
  except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
 return router
