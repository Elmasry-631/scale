import logging
import os
import secrets
from contextlib import asynccontextmanager
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Response, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

from scale_reader import reader_from_env

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


def _parse_origins(value: str):
    return [origin.strip() for origin in value.split(",") if origin.strip()]


CORS_ORIGINS = _parse_origins(os.getenv("CORS_ORIGINS", ""))
API_KEY = os.getenv("SCALE_API_KEY", "")

scale_reader = reader_from_env()
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(key: Optional[str] = Security(api_key_header)):
    """Reject requests without the configured key. No key configured means open access."""
    if API_KEY and not secrets.compare_digest((key or "").encode(), API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Run the background reader for the lifetime of the API process."""
    if not API_KEY:
        logger.warning("SCALE_API_KEY is not set; the API accepts unauthenticated requests")
    scale_reader.start()
    try:
        yield
    finally:
        scale_reader.stop()


app = FastAPI(title="Weighing Scale API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)


class WeightResponse(BaseModel):
    weight: float
    unit: str
    timestamp: str


class WeightPendingResponse(BaseModel):
    error: str


class HealthResponse(BaseModel):
    status: str
    running: bool
    serial_connected: bool
    port: str
    last_timestamp: Optional[str] = None
    last_error: Optional[str] = None


@app.get(
    "/api/weight",
    response_model=WeightResponse,
    responses={401: {}, 503: {"model": WeightPendingResponse}},
    summary="Get latest scale reading",
    description="Returns the current stable weight, or 503 if there is no fresh reading.",
    dependencies=[Depends(require_api_key)],
)
def get_weight():
    """جلب آخر قراءة من الميزان Alfareed A2 كـ JSON."""
    data = scale_reader.get_latest_data()
    if data["weight"] is None:
        return JSONResponse(status_code=503, content={"error": "No data yet."})
    return data


@app.get(
    "/api/health",
    response_model=HealthResponse,
    responses={401: {}, 503: {"model": HealthResponse}},
    summary="Health and diagnostics",
    description="200 'ok' when a fresh reading is available, otherwise 503 'degraded'.",
    dependencies=[Depends(require_api_key)],
)
def health(response: Response):
    """Endpoint للفحص السريع (هل الخدمة تعمل؟)."""
    # Status first: a disconnect between the two reads then shows as degraded, never ok.
    status = scale_reader.get_status()
    healthy = scale_reader.get_latest_data()["weight"] is not None
    if not healthy:
        response.status_code = 503
    return {"status": "ok" if healthy else "degraded", **status}


# لتشغيل الخادم: uvicorn api:app --host 127.0.0.1 --port 8000
