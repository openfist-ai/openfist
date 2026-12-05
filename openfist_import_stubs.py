import sys
import types
from typing import Optional


OPTIONAL_DEPENDENCY_ROOTS = {"httpx", "fastapi", "pydantic", "starlette", "uvicorn", "websockets"}


def ensure_openfist_optional_dependency_stubs(missing_name: Optional[str] = None) -> bool:
    root_name = str(missing_name or "").strip().split(".", 1)[0]
    if root_name and root_name not in OPTIONAL_DEPENDENCY_ROOTS:
        return False

    installed_any = False

    if "httpx" not in sys.modules:
        httpx = types.ModuleType("httpx")

        class HTTPError(Exception):
            pass

        class HTTPStatusError(HTTPError):
            def __init__(self, message: str = "", request=None, response=None):
                super().__init__(message)
                self.request = request
                self.response = response

        class Limits:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs

        class Response:
            def __init__(self, status_code: int = 200, json_payload=None, text: str = "", headers=None):
                self.status_code = status_code
                self._json_payload = {} if json_payload is None else json_payload
                self.text = text
                self.headers = headers or {}
                self.content = b""

            def json(self):
                return self._json_payload

            def raise_for_status(self):
                if int(self.status_code) >= 400:
                    raise HTTPStatusError(self.text or f"HTTP {self.status_code}", response=self)

            async def aclose(self):
                return None

            async def aread(self):
                return b""

            async def aiter_bytes(self):
                if False:
                    yield b""

        class AsyncClient:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs
                self.is_closed = False

            async def get(self, *args, **kwargs):
                raise HTTPError("httpx stub: network access unavailable in this environment")

            async def post(self, *args, **kwargs):
                raise HTTPError("httpx stub: network access unavailable in this environment")

            async def request(self, *args, **kwargs):
                raise HTTPError("httpx stub: network access unavailable in this environment")

            async def send(self, *args, **kwargs):
                raise HTTPError("httpx stub: network access unavailable in this environment")

            def build_request(self, *args, **kwargs):
                return {"args": args, "kwargs": kwargs}

            async def aclose(self):
                self.is_closed = True

        httpx.AsyncClient = AsyncClient
        httpx.HTTPError = HTTPError
        httpx.HTTPStatusError = HTTPStatusError
        httpx.Limits = Limits
        httpx.Response = Response
        sys.modules["httpx"] = httpx
        installed_any = True

    if "fastapi" not in sys.modules:
        fastapi = types.ModuleType("fastapi")

        class HTTPException(Exception):
            def __init__(self, status_code: int = 500, detail: str = ""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        class Request:
            def __init__(self, headers=None):
                self.headers = headers or {}

        def Query(default=None, **kwargs):
            return default

        class FastAPI:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs

            def _decorator(self, *args, **kwargs):
                def inner(func):
                    return func

                return inner

            get = post = put = patch = delete = websocket = on_event = middleware = _decorator

            def mount(self, *args, **kwargs):
                return None

            def include_router(self, *args, **kwargs):
                return None

        def _param(default=None, *args, **kwargs):
            return default

        class UploadFile:  # minimal placeholder for type annotations
            filename = ""

        class WebSocket:  # minimal placeholder for type annotations
            pass

        fastapi.FastAPI = FastAPI
        fastapi.HTTPException = HTTPException
        fastapi.Query = Query
        fastapi.Request = Request
        # openfist_main.py also imports these; without them the stub path failed at import time
        fastapi.Body = _param
        fastapi.File = _param
        fastapi.Form = _param
        fastapi.Header = _param
        fastapi.Depends = _param
        fastapi.UploadFile = UploadFile
        fastapi.WebSocket = WebSocket
        sys.modules["fastapi"] = fastapi

        responses = types.ModuleType("fastapi.responses")

        class _Response:
            def __init__(self, content=None, status_code: int = 200, headers=None, media_type=None, background=None, **kwargs):
                self.content = content
                self.status_code = status_code
                self.headers = headers or {}
                self.media_type = media_type
                self.background = background
                self.extra = kwargs

        responses.FileResponse = _Response
        responses.HTMLResponse = _Response
        responses.PlainTextResponse = _Response
        responses.RedirectResponse = _Response
        responses.Response = _Response
        responses.StreamingResponse = _Response
        sys.modules["fastapi.responses"] = responses
        installed_any = True

    if "pydantic" not in sys.modules:
        pydantic = types.ModuleType("pydantic")

        class BaseModel:
            def __init__(self, **kwargs):
                for key, value in kwargs.items():
                    setattr(self, key, value)

            def model_dump(self):
                return dict(self.__dict__)

        def Field(default=None, **kwargs):
            return default

        pydantic.BaseModel = BaseModel
        pydantic.Field = Field
        sys.modules["pydantic"] = pydantic
        installed_any = True

    if "starlette.background" not in sys.modules:
        starlette = sys.modules.get("starlette")
        if starlette is None:
            starlette = types.ModuleType("starlette")
            sys.modules["starlette"] = starlette

        background = types.ModuleType("starlette.background")

        class BackgroundTask:
            def __init__(self, func, *args, **kwargs):
                self.func = func
                self.args = args
                self.kwargs = kwargs

        background.BackgroundTask = BackgroundTask
        sys.modules["starlette.background"] = background
        installed_any = True

    if "uvicorn" not in sys.modules:
        uvicorn = types.ModuleType("uvicorn")

        def run(*args, **kwargs):
            return None

        uvicorn.run = run
        sys.modules["uvicorn"] = uvicorn
        installed_any = True

    return installed_any