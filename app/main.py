from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import errors
from app.config import settings
from app.db import close_pool, open_pool
from app.routers import documents, me, people, plans


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    open_pool()
    yield
    close_pool()


app = FastAPI(title="Daftar API", version="0.1.0", lifespan=lifespan)
errors.install(app)
for router in (me.router, people.router, documents.router, plans.router):
    app.include_router(router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.env}
