import importlib.util
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from voice_agent.bridge import RpcError, UncertainOutcome
from voice_agent.config import Config
from voice_agent.controller import Conflict, Controller


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(StrictModel):
    token: str = Field(default="", max_length=256)


class Selection(StrictModel):
    profileId: str = Field(min_length=1, max_length=100)
    generation: str


class Command(StrictModel):
    commandId: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9:_-]+$")
    goal: str = Field(min_length=1, max_length=8000)
    generation: str


class Control(StrictModel):
    actionId: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9:_-]+$")
    action: Literal["stop", "steer", "approve", "reject", "answer", "recover"]
    generation: str
    handle: str | None = Field(default=None, max_length=100)
    message: str | None = Field(default=None, min_length=1, max_length=8000)


class Offer(StrictModel):
    sdp: str = Field(min_length=1, max_length=150000)
    type: Literal["offer"]
    pc_id: str | None = Field(default=None, max_length=100)
    restart_pc: bool = False


class Candidate(StrictModel):
    candidate: str = Field(max_length=4000)
    sdp_mid: str = Field(max_length=100)
    sdp_mline_index: int = Field(ge=0, le=100)


class Patch(StrictModel):
    pc_id: str = Field(min_length=1, max_length=100)
    candidates: list[Candidate] = Field(max_length=64)


def create_app(config=None):
    config = config or Config.from_env()
    session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    token = config.token
    if not token and config.mode != "demo":
        config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        token_path = config.data_dir / "access-token"
        if not token_path.exists():
            fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as out:
                out.write(secrets.token_urlsafe(32))
        token = token_path.read_text().strip()

    @asynccontextmanager
    async def lifespan(app):
        app.state.controller = Controller(config)
        await app.state.controller.start()
        yield
        await app.state.controller.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def security(request, call_next):
        # Do not trust forwarded Host/Origin as authority. Match the configured public origin.
        if request.headers.get("host", "").lower() != urlsplit(config.origin).netloc.lower():
            return JSONResponse({"detail": "Unrecognized Host"}, 403)
        if request.url.path.startswith("/api/"):
            mutation = request.method not in {"GET", "HEAD"}
            if mutation and request.headers.get("origin") != config.origin:
                return JSONResponse({"detail": "Origin rejected"}, 403)
            if request.url.path != "/api/session":
                if not secrets.compare_digest(request.cookies.get("voice_session", ""), session):
                    return JSONResponse({"detail": "Unlock this local session first"}, 401)
                if mutation and not secrets.compare_digest(
                    request.headers.get("x-csrf-token", ""), csrf
                ):
                    return JSONResponse({"detail": "CSRF token missing or stale"}, 403)
            if mutation:
                # Bound actual bytes, including chunked requests without Content-Length.
                body = bytearray()
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > 200000:
                        return JSONResponse({"detail": "Request too large"}, 413)
                request._body = bytes(body)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(self)"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(UncertainOutcome)
    async def uncertain(request, exc):
        return JSONResponse({"detail": str(exc)}, 503)

    @app.exception_handler(RpcError)
    async def rpc_error(request, exc):
        return JSONResponse(
            {"detail": "Runtime rejected the request. Inspect the task state."}, 502
        )

    @app.get("/api/session")
    async def session_info():
        return {"demo": config.mode == "demo"}

    @app.post("/api/session")
    async def login(body: Login):
        if config.mode != "demo" and not secrets.compare_digest(body.token, token):
            raise HTTPException(401, "Incorrect local access token")
        response = JSONResponse({"csrf": csrf})
        response.set_cookie(
            "voice_session",
            session,
            httponly=True,
            samesite="strict",
            secure=config.origin.startswith("https:"),
        )
        return response

    @app.get("/api/snapshot")
    async def snapshot(request: Request):
        return {
            **request.app.state.controller.snapshot(),
            "csrf": csrf,
            "voiceInstalled": importlib.util.find_spec("pipecat") is not None,
        }

    @app.get("/api/events")
    async def events(request: Request, after: int = 0):
        return {"events": request.app.state.controller.store.events(max(0, after))}

    @app.post("/api/profile")
    async def select(body: Selection, request: Request):
        controller = request.app.state.controller
        controller.check_generation(body.generation)
        await controller.select(body.profileId)
        return controller.snapshot()

    @app.post("/api/commands", status_code=202)
    async def submit(body: Command, request: Request):
        return await request.app.state.controller.submit(body.commandId, body.goal, body.generation)

    @app.post("/api/tasks/{command_id}/control", status_code=202)
    async def control(command_id: str, body: Control, request: Request):
        if body.action in {"answer", "steer"} and not body.message:
            raise HTTPException(422, "This action requires a message")
        return await request.app.state.controller.control(
            command_id,
            body.actionId,
            body.action,
            body.generation,
            **body.model_dump(exclude={"actionId", "action", "generation"}, exclude_none=True),
        )

    @app.post("/api/tasks/{command_id}/inspect")
    async def inspect(command_id: str, request: Request):
        return await request.app.state.controller.inspect(command_id)

    @app.post("/api/tasks/{command_id}/recovery-preview")
    async def preview(command_id: str, request: Request):
        return await request.app.state.controller.recovery_preview(command_id)

    async def media(request):
        controller = request.app.state.controller
        if not controller.snapshot()["voiceConfigured"] or not controller.selected:
            raise HTTPException(
                409,
                "Voice needs a selected real profile, DEEPGRAM_API_KEY and "
                + ("MESH_API_KEY" if config.llm_provider == "mesh" else "OPENAI_API_KEY")
                + ". Text controls remain available.",
            )
        if not importlib.util.find_spec("pipecat"):
            raise HTTPException(503, "Install the voice extra: uv sync --extra voice")
        if not controller.media:
            from voice_agent.speech import Media

            controller.media = Media(controller)
        return controller.media

    @app.post("/api/offer")
    async def offer(body: Offer, request: Request):
        manager = await media(request)
        return await manager.offer(body.model_dump())

    @app.patch("/api/offer")
    async def patch(body: Patch, request: Request):
        manager = await media(request)
        await manager.patch(body.model_dump())
        return {"ok": True}

    @app.post("/api/voice/quiet")
    async def quiet(request: Request):
        controller = request.app.state.controller
        if controller.media:
            await controller.media.quiet()
        return {"playback": "interrupted", "task": "unchanged"}

    @app.get("/health")
    async def health():
        return {"ok": True}

    dist = Path(__file__).parent / "static"
    if not dist.exists():
        dist = Path(__file__).resolve().parent.parent / "web" / "dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/favicon.ico")
    async def favicon():
        if not (dist / "favicon.ico").exists():
            raise HTTPException(404, "Favicon not found")
        return FileResponse(dist / "favicon.ico", media_type="image/vnd.microsoft.icon")

    @app.get("/")
    async def index():
        if not (dist / "index.html").exists():
            raise HTTPException(503, "Build the browser first: bun run --cwd web build")
        return FileResponse(dist / "index.html")

    return app


def main():
    import uvicorn

    uvicorn.run(
        "voice_agent.app:create_app",
        factory=True,
        host=os.getenv("VOICE_HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "7860")),
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
