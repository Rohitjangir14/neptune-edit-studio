"""Admit the local UI or explicitly configured browser origins before routing."""
import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse


def _origin(value):
    if not value or any(ord(c)<=32 or ord(c)==127 or c in '\\?#*' for c in value):return None
    try:
        url=urlsplit(value)
        if url.scheme not in ('http','https') or not url.hostname or url.username is not None or url.password is not None:
            return None
        if url.path or url.query or url.fragment:return None
        port=url.port if url.port is not None else (443 if url.scheme=='https' else 80)
        if not 1<=port<=65535:return None
        authority=('['+url.hostname+']') if ':' in url.hostname else url.hostname
        if url.port is not None:authority+=':'+str(url.port)
        if url.netloc.lower()!=authority.lower():return None
        return url.scheme,url.hostname.lower(),port
    except ValueError:return None


class BrowserOriginMiddleware:
    def __init__(self,app,allowed_origins=None):
        self.app=app
        if allowed_origins is None:
            allowed_origins=[v.strip() for v in os.environ.get('NEPTUNE_ALLOWED_ORIGINS','').split(',') if v.strip()]
        self.allowed=frozenset(_origin(value) for value in allowed_origins)
        if None in self.allowed:raise ValueError('NEPTUNE_ALLOWED_ORIGINS requires exact http(s) origins without paths or wildcards')

    async def __call__(self,scope,receive,send):
        if scope['type'] not in ('http','websocket'):
            await self.app(scope,receive,send);return
        headers=Headers(scope=scope);origins=headers.getlist('origin')
        scheme={'ws':'http','wss':'https'}.get(scope['scheme'],scope['scheme'])
        target=_origin(scheme+'://'+headers.get('host',''))
        local_target=target is not None and target[1] in ('localhost','127.0.0.1','::1')
        trusted_target=local_target or target in self.allowed
        if origins:
            origin=_origin(origins[0]) if len(origins)==1 else None
            admitted=origin is not None and (origin in self.allowed or (local_target and origin==target))
        else:
            # CLI/API clients have neither header. Browser requests without
            # Origin still carry Fetch Metadata (including navigations/media).
            site=headers.get('sec-fetch-site')
            document=(scope['type']=='http' and scope['method']=='GET' and headers.get('sec-fetch-mode')=='navigate'
                      and headers.get('sec-fetch-dest')=='document' and (scope['path']=='/' or scope['path'].endswith('.html')))
            admitted=site is None or (trusted_target and (site in ('same-origin','none') or document))
        if not admitted:
            if scope['type']=='websocket':await send({'type':'websocket.close','code':1008})
            else:
                response=JSONResponse({'code':'origin_not_allowed','message':'Browser origin is not allowed'},status_code=403,
                                      headers={'Vary':'Origin','Cache-Control':'no-store'})
                await response(scope,receive,send)
            return
        if origins and scope['type']=='http':
            # Bind Starlette's CORS handling to this validated request only;
            # dynamic local ports need no wildcard or shared mutable allowlist.
            cors=CORSMiddleware(self.app,allow_origins=[origins[0]],allow_credentials=True,
                                allow_methods=['*'],allow_headers=['*'])
            await cors(scope,receive,send)
        else:await self.app(scope,receive,send)
