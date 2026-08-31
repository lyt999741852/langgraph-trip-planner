"""FastAPI 主应用。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ..config import get_settings, print_config, validate_config
from ..services.mcp_client import close_amap_mcp_client
from .routes import map as map_routes
from .routes import knowledge, memory, observability, poi, trip

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    print(f"\n{'=' * 60}\n{settings.app_name} v{settings.app_version}\n{'=' * 60}")
    print_config()
    validate_config()
    print("配置验证通过，API 文档：http://localhost:8000/docs\n")
    try:
        yield
    finally:
        await asyncio.to_thread(close_amap_mcp_client)
        print("应用正在关闭")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="基于 LangGraph 的可审计智能旅行规划 API",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(trip.router, prefix="/api")
app.include_router(knowledge.router, prefix="/api")
app.include_router(memory.router, prefix="/api")
app.include_router(observability.router, prefix="/api")
app.include_router(poi.router, prefix="/api")
app.include_router(map_routes.router, prefix="/api")


@app.get("/")
async def root():
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "running",
        "docs": "/docs",
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "service": settings.app_name,
        "version": settings.app_version,
    }
