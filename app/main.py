from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.core.logging import request_id_middleware
from app.domains.registry import get_domain_registry
from app.modules.admissions.router import router as admissions_router
from app.modules.ai.router import router as ai_router
from app.modules.auth.router import router as auth_router
from app.modules.datasources.datasets_router import router as datasets_router
from app.modules.datasources.router import router as datasources_router
from app.modules.governance.router import router as governance_router
from app.modules.ingestion.router import router as ingestion_router
from app.modules.manager.router import router as manager_router
from app.modules.nlq.dependencies import get_nlq_service
from app.modules.nlq.router import router as nlq_router
from app.modules.notifications.router import router as notifications_router
from app.modules.pipeline.routers import (
    cleaning_runs_router,
    cleaning_setup_router,
    data_quality_issues_router,
    pipeline_router,
    profiles_router,
    quarantine_records_router,
    snapshots_router,
)
from app.modules.pipeline.routers.auto_pipeline import router as auto_pipeline_router
from app.modules.pipeline.routers.gold import router as gold_router
from app.modules.staff.router import router as staff_router
from app.modules.system.router import router as system_router
from app.modules.users.router import router as users_router
from app.modules.viewer.router import router as viewer_router
from app.providers import provide_nlq_service


def create_app() -> FastAPI:
    """Tạo và cấu hình ứng dụng FastAPI."""
    get_domain_registry()
    application = FastAPI(
        title="UniLake AI API",
        description="UniLake AI - Multi-source Data Lake Platform API",
        version="1.0.0",
    )

    application.middleware("http")(request_id_middleware)
    application.add_exception_handler(AppException, app_exception_handler)
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    application.add_exception_handler(StarletteHTTPException, http_exception_handler)
    application.add_exception_handler(Exception, unhandled_exception_handler)
    application.dependency_overrides[get_nlq_service] = provide_nlq_service

    api_prefix = settings.api_v1_prefix
    application.include_router(auth_router, prefix=api_prefix)
    application.include_router(users_router, prefix=api_prefix)
    application.include_router(datasources_router, prefix=api_prefix)
    application.include_router(datasets_router, prefix=api_prefix)
    application.include_router(ingestion_router, prefix=api_prefix)
    application.include_router(admissions_router, prefix=api_prefix)
    application.include_router(pipeline_router, prefix=api_prefix)
    application.include_router(auto_pipeline_router, prefix=api_prefix)
    application.include_router(gold_router, prefix=api_prefix)
    application.include_router(profiles_router, prefix=api_prefix)
    application.include_router(snapshots_router, prefix=api_prefix)
    application.include_router(cleaning_runs_router, prefix=api_prefix)
    application.include_router(cleaning_setup_router, prefix=api_prefix)
    application.include_router(quarantine_records_router, prefix=api_prefix)
    application.include_router(data_quality_issues_router, prefix=api_prefix)
    application.include_router(governance_router, prefix=api_prefix)
    application.include_router(nlq_router, prefix=api_prefix)
    application.include_router(ai_router, prefix=api_prefix)
    application.include_router(staff_router, prefix=api_prefix)
    application.include_router(manager_router, prefix=api_prefix)
    application.include_router(viewer_router, prefix=api_prefix)
    application.include_router(notifications_router, prefix=api_prefix)
    application.include_router(system_router, prefix=api_prefix)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=settings.cors_origin_regex_pattern,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Total-Count", "X-Next-Offset"],
    )
    return application


app = create_app()


@app.get("/")
def read_root() -> dict[str, str]:
    return {"message": "Welcome to UniLake AI API"}


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
