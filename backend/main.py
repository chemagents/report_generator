import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import httpx

from database import init_db
from config import OPENROUTER_API_KEY
from routers import projects, research, reports

logger = logging.getLogger(__name__)
OPENROUTER_BASE = "https://openrouter.ai/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Report Generator", lifespan=lifespan)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    if isinstance(exc, httpx.HTTPStatusError):
        body = exc.response.text[:500] if exc.response else str(exc)
        return JSONResponse(status_code=502, content={"detail": f"Ошибка внешнего API: {body}"})
    return JSONResponse(status_code=500, content={"detail": f"Внутренняя ошибка сервера: {type(exc).__name__}: {exc}"})

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://10.0.5.55:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(projects.router)
app.include_router(research.router)
app.include_router(reports.router)


@app.get("/api/models")
async def list_models():
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{OPENROUTER_BASE}/models",
            headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        return [
            {"id": m["id"], "name": m.get("name", m["id"])}
            for m in sorted(data, key=lambda x: x.get("name", x["id"]))
        ]


@app.get("/api/health")
async def health():
    return {"status": "ok"}
