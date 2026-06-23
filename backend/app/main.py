from fastapi import FastAPI
from app.errors import register_handlers
from app.routers import health


def create_app() -> FastAPI:
    app = FastAPI(title="MockPlant", version="0.1.0")
    register_handlers(app)
    app.include_router(health.router, prefix="/api/v1")
    return app


app = create_app()
