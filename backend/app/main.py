import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.core.config import settings
from app.core.database import initialize_database
from app.services.audit_job_worker import start_audit_worker_pool, stop_audit_worker_pool
from app.services.drive_operations import run_drive_recovery
from app.services.export_job_worker import run_export_worker
from app.services.notification_events import run_notification_scheduler


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    worker_pool = await start_audit_worker_pool(settings.audit_worker_count)
    from app.services.user_deletion_worker import run_cleanup
    cleanup_stop = asyncio.Event()
    cleanup_task = asyncio.create_task(run_cleanup(cleanup_stop))
    drive_stop = asyncio.Event()
    drive_task = asyncio.create_task(run_drive_recovery(drive_stop))
    export_stop = asyncio.Event()
    export_task = asyncio.create_task(run_export_worker(export_stop))
    notification_stop = asyncio.Event()
    notification_task = asyncio.create_task(run_notification_scheduler(notification_stop))
    from app.services.extension_worker import run_extension_worker
    extension_stop = asyncio.Event()
    extension_task = asyncio.create_task(run_extension_worker(extension_stop))
    from app.services.flow_import_workspace import run_workspace_cleanup
    workspace_stop = asyncio.Event()
    workspace_task = asyncio.create_task(run_workspace_cleanup(workspace_stop))
    from app.services.group_flow_tasks import run_group_flow_worker
    group_flow_stop = asyncio.Event()
    group_flow_task = asyncio.create_task(run_group_flow_worker(group_flow_stop))
    try:
        yield
    finally:
        workspace_stop.set()
        group_flow_stop.set()
        extension_stop.set()
        notification_stop.set()
        cleanup_stop.set()
        drive_stop.set()
        export_stop.set()
        await notification_task
        await export_task
        await cleanup_task
        await drive_task
        await workspace_task
        await group_flow_task
        await extension_task
        await stop_audit_worker_pool(worker_pool)


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    from app.core.extension_state import StateUnavailable, StateConflict

    @app.exception_handler(StateUnavailable)
    async def extension_unavailable(_request, _exception):
        return JSONResponse(status_code=503, content={"detail": "机器人状态服务暂不可用，请稍后重试"})

    @app.exception_handler(StateConflict)
    async def extension_conflict(_request, exception):
        return JSONResponse(status_code=409, content={"detail": str(exception)})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router, prefix="/api")
    return app


app = create_app()
