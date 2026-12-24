# -*- coding: utf-8 -*-
"""应用工厂：路由挂载、CORS、统一错误体、启动预热、静态前端挂载。

启动：``python -m app.main`` 或 ``uvicorn app.main:app --port 8000``。
"""
from __future__ import annotations

import asyncio
import mimetypes
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.deps import get_llm_service, get_retrieval_service
from app.api.routers import admin, chat, conversations, feedback, health, sources
from app.api.routers import eval as eval_router
from app.core.logging import get_logger, request_id_var, setup_logging
from app.core.settings import BASE_DIR, get_settings

APP_VERSION = "2.0.0"
log = get_logger(__name__)

# Windows 注册表把 .js 登记成 text/plain，mimetypes 会照搬，导致浏览器拒绝执行
# 前端构建产物（页面白屏）。启动时显式覆盖静态资源类型。
for _ext, _type in ((".js", "application/javascript"), (".mjs", "application/javascript"),
                    (".css", "text/css"), (".json", "application/json"),
                    (".svg", "image/svg+xml"), (".woff2", "font/woff2"),
                    (".woff", "font/woff"), (".map", "application/json")):
    mimetypes.add_type(_type, _ext)

# 本机/校园网访问不到 cdn.jsdelivr.net（FastAPI 默认 CDN），改用同一镜像的 fastly 域名
_SWAGGER_CDN = "https://fastly.jsdelivr.net/npm/swagger-ui-dist@5"


def _warm_structured() -> None:
    """预热结构化表库：首次解析全部 xlsx 需数秒，放在启动期做完，避免首个问题变慢。"""
    try:
        from src.structured import _store

        _store()
        log.info("结构化表库预热完成")
    except Exception as exc:  # noqa: BLE001
        log.warning("结构化表库预热失败：%s", exc)


async def _preload_index() -> None:
    """后台预加载索引：失败不影响启动（/health 会显示 degraded）。"""
    try:
        await get_retrieval_service().ensure_loaded()
        log.info("索引加载完成：%s", get_retrieval_service().status())
    except Exception as exc:  # noqa: BLE001
        log.warning("索引未就绪：%s", exc)
    await asyncio.to_thread(_warm_structured)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.warmup:
        await get_llm_service().warmup()
    task = asyncio.create_task(_preload_index())
    yield
    task.cancel()
    get_retrieval_service().close()


def create_app() -> FastAPI:
    settings = get_settings()
    settings.apply_to_legacy_config()
    setup_logging(settings.log_level)

    app = FastAPI(title="南京邮电大学校园信息问答", version=APP_VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def _no_cache_html(request, call_next):
        """HTML 入口不缓存：前端重新构建后浏览器总能拿到新的资源哈希，避免旧界面残留。"""
        resp = await call_next(request)
        path = request.url.path
        if path in ("/", "/index.html") or path.endswith(".html"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
        return resp

    @app.get("/docs", include_in_schema=False)
    async def _docs() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url=app.openapi_url,
            title=f"{app.title} - API 文档",
            swagger_js_url=f"{_SWAGGER_CDN}/swagger-ui-bundle.js",
            swagger_css_url=f"{_SWAGGER_CDN}/swagger-ui.css",
            swagger_favicon_url=f"{_SWAGGER_CDN}/favicon-32x32.png",
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def _request_id(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:8]
        request_id_var.set(rid)
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": f"HTTP_{exc.status_code}", "message": str(exc.detail),
                     "request_id": request_id_var.get()},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"code": "VALIDATION", "message": "请求参数不合法",
                     "detail": exc.errors(), "request_id": request_id_var.get()},
        )

    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(conversations.router)
    app.include_router(sources.router)
    app.include_router(feedback.router)
    app.include_router(eval_router.router)
    app.include_router(admin.router)

    dist = BASE_DIR / "frontend" / "dist"
    web = BASE_DIR / "app" / "web"
    if dist.exists():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
        try:
            import re as _re
            _html = (dist / "index.html").read_text(encoding="utf-8")
            _m = _re.search(r"assets/(index-[A-Za-z0-9_-]+\.js)", _html)
            log.info("前端挂载：frontend/dist（%s，index.html 禁止缓存）",
                     _m.group(1) if _m else "index.html")
        except Exception:  # noqa: BLE001
            log.info("前端挂载：frontend/dist")
    elif (web / "index.html").exists():
        app.mount("/web", StaticFiles(directory=str(web), html=True), name="web")

        @app.get("/", include_in_schema=False)
        async def _root():
            return FileResponse(str(web / "index.html"))
    else:
        @app.get("/", include_in_schema=False)
        async def _root_json():
            return {"service": "njupt-rag-web", "version": APP_VERSION,
                    "docs": "/docs", "health": "/api/health"}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    _s = get_settings()
    uvicorn.run("app.main:app", host=_s.host, port=_s.port, reload=False)
