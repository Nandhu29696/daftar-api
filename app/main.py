import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import errors
from app.config import settings
from app.db import close_pool, open_pool
from app.routers import (
    actions,
    activity,
    ask,
    costs,
    devices,
    documents,
    forms,
    me,
    people,
    plans,
    trip_plans,
    trips,
    weather,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    open_pool()
    yield
    close_pool()


app = FastAPI(title="Daftar API", version="0.1.0", lifespan=lifespan)
errors.install(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    # Flutter web picks a random port in development.
    allow_origin_regex=(
        r"http://(localhost|127\.0\.0\.1)(:\d+)?"
        if settings.env in ("development", "test")
        else None
    ),
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
for router in (
    me.router,
    people.router,
    documents.router,
    plans.router,
    actions.router,
    devices.router,
    ask.router,
    activity.router,
    costs.router,
    forms.router,
    trips.router,
    trip_plans.router,
    weather.router,
):
    app.include_router(router)


@app.get("/health")
def health() -> dict[str, str]:
    """`version` is the git commit deploy.sh built from, so a deploy can be checked from outside."""
    return {"status": "ok", "env": settings.env, "version": os.environ.get("BUILD_SHA", "unknown")}
