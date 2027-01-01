"""同源提供面板和接口，服务只绑定回环地址。"""

import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import intelligence, sources
from .service import Monitor, describe
from .storage import ApiConnection, Settings, Store, home


class Link(BaseModel):
    url: str = Field(max_length=500)


def application(folder: Path | None = None):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal monitor
        monitor = Monitor(Store((folder or home()) / "monitor.sqlite3"))
        await monitor.start()
        try:
            yield
        finally:
            await monitor.close()

    monitor: Monitor
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        # 防范外站借用户浏览器修改设置、触发收费请求以及 DNS 重绑定。
        if (
            host.split(":")[0] not in ("localhost", "127.0.0.1")
            or origin
            and origin != "http://" + host
            or request.method != "GET"
            and request.headers.get("X-Reset-Monitor") != "1"
        ):
            return JSONResponse({"detail": "仅接受本机同源请求"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.get("/api/health")
    async def health():
        return {"service": "codex-reset-monitor", "pid": os.getpid()}

    @app.get("/api/dashboard")
    async def dashboard():
        return monitor.snapshot()

    @app.get("/api/codex/models")
    async def models():
        # 仅打开设置时按需查询，列表不可用也不影响手动填写和保存。
        try:
            return await intelligence.codex_models()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
            raise HTTPException(503, "模型列表暂不可用，可直接输入模型名") from exc

    @app.post("/api/models")
    async def api_models(connection: ApiConnection):
        # 本机以请求体接收尚未保存的配置，密钥不进入 URL、返回值或数据库。
        key = connection.resolve_key(monitor.store.settings)
        if not key:
            raise HTTPException(400, "请填写当前 API 地址对应的密钥")
        try:
            return await intelligence.api_models(monitor.client, connection.base_url, key)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError) as exc:
            raise HTTPException(502, "无法读取 API 模型列表，可直接输入模型名") from exc

    @app.post("/api/refresh")
    async def refresh():
        # 缓存命中时不伪造新的检查时间。
        started = monitor.refresh()
        return {"ok": True, "started": started}

    @app.post("/api/settings")
    async def configure(config: Settings, clear_api: bool = False, clear_x: bool = False):
        store = monitor.store
        old = store.settings
        # 旧页面或客户端未提交的检查周期和保留天数沿用原值。
        for key in ("feed_interval", "history_interval", "quota_interval", "retention_days"):
            if key not in config.model_fields_set:
                setattr(config, key, getattr(old, key))
        if not clear_api:
            config.api_key = config.resolve_key(old)
        if not config.x_token and not clear_x:
            config.x_token = old.x_token
        if config.provider == "api" and not config.api_key:
            raise HTTPException(400, "使用 API 或更换地址后请填写对应的密钥")
        if config.x_enabled and not config.x_token:
            raise HTTPException(400, "开启 X API 需要 Bearer Token")
        store.put("settings", config.model_dump())
        if config != old:
            # 改动检查间隔不应重置模型的失败计数。
            if any(
                getattr(config, k) != getattr(old, k)
                for k in ("provider", "api_model", "codex_model", "base_url", "api_key")
            ):
                with store.db:
                    store.db.execute("UPDATE posts SET retry=0,attempts=0 WHERE analysis IS NULL")
                monitor.health.pop("model", None)
                store.put("health", monitor.health)
            monitor.refresh()
        return config.public()

    @app.post("/api/posts")
    async def import_post(body: Link):
        try:
            ident = sources.post_id(body.url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        async with monitor.verification_lock:
            try:
                row = await monitor.read_post(ident)
            except RuntimeError as exc:
                raise HTTPException(429, str(exc)) from exc
            except (ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
                raise HTTPException(502, "原帖读取失败，" + describe(exc)) from exc
            monitor.store.insert(row)
        monitor.kick_model()
        return {"id": ident}

    @app.get("/api/posts/{ident}")
    async def post_detail(ident: str):
        rows = monitor.store.posts("id=?", (ident,))
        if not rows:
            raise HTTPException(404, "没有此帖")
        return rows[0]

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
    return app
