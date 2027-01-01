from fastapi import APIRouter, Depends

from app.api.routes import (
    ai,
    auth,
    bot,
    bot_documents,
    bot_group_flows,
    content_templates,
    database_admin,
    export_jobs,
    flow_imports,
    flow_roster,
    health,
    manual_reviews,
    organizations,
    private_tasks,
    model_connections,
    sms_auth,
    student_flows,
    student_memory_fill,
    student_memory_graph,
    student_memory_consistency,
    student_observations,
    submissions,
    teacher_invitations,
    templates,
    unified_drive,
    unified_identity,
    unified_memory,
    user_admin,
    workflow_admin,
    workflow_blueprints,
    workflow_groups,
    workflows,
)

api_router = APIRouter()
api_router.include_router(unified_identity.router, tags=["unified-identity"])
api_router.include_router(unified_memory.router, tags=["unified-memory"])
api_router.include_router(private_tasks.router, tags=["private-tasks"])
api_router.include_router(organizations.router, tags=["organizations"])
api_router.include_router(unified_drive.router, tags=["unified-drive"])
api_router.include_router(flow_imports.router, prefix="/flow-imports", tags=["flow-imports"])
api_router.include_router(export_jobs.router, prefix="/workflow-admin", tags=["export-jobs"])
api_router.include_router(user_admin.router, prefix="/admin", tags=["user-admin"])
api_router.include_router(health.router, tags=["health"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(sms_auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(
    database_admin.router, prefix="/admin/database", tags=["database-admin"]
)
api_router.include_router(
    teacher_invitations.router,
    prefix="/admin/teacher-invitations",
    tags=["teacher-invitations"],
)
api_router.include_router(templates.router, prefix="/templates", tags=["templates"])
api_router.include_router(submissions.router, prefix="/submissions", tags=["submissions"])
api_router.include_router(ai.router, prefix="/ai", tags=["ai"])
api_router.include_router(ai.teacher_router, prefix="/workflow-admin", tags=["work-assistant"])
api_router.include_router(workflows.router, prefix="/workflows", tags=["workflows"])
api_router.include_router(
    workflow_groups.router,
    prefix="/workflow-groups",
    tags=["workflow-groups"],
)
api_router.include_router(flow_roster.router, prefix="/workflows", tags=["flow-roster"])
api_router.include_router(student_flows.router, prefix="/student", tags=["student-flows"])
api_router.include_router(student_memory_fill.router, prefix="/student", tags=["student-memory-fill"])
api_router.include_router(student_memory_graph.router, prefix="/student", tags=["student-memory-graph"])
api_router.include_router(student_memory_consistency.router, prefix="/student", tags=["student-memory-consistency"])
api_router.include_router(content_templates.student_router, prefix="/student", tags=["student-content"])
api_router.include_router(student_observations.router, prefix="/student", tags=["student-observations"])
api_router.include_router(student_observations.router, prefix="/workspace", tags=["personal-observations"])
# Register the shared list first so it wins over the compatibility router's list.
runtime = APIRouter(dependencies=[Depends(student_flows.verify_runtime_credentials)])
runtime.add_api_route("/flows", student_flows.workspace_flows, methods=["GET"])
runtime.include_router(student_flows.router)
runtime.include_router(student_memory_fill.router)
runtime.include_router(student_memory_consistency.router)
runtime.include_router(content_templates.student_router)
runtime.add_api_route("/sequence-session", student_observations.sequence_session, methods=["GET"],
                      route_class_override=student_observations.PrivateObservationRoute)
runtime.add_api_route("/sequence-events", student_observations.client_events, methods=["POST"],
                      route_class_override=student_observations.PrivateObservationRoute)
api_router.include_router(runtime, prefix="/workflow-runtime", tags=["workflow-runtime"])

api_router.add_api_route("/workspace/flows", student_flows.workspace_flows, methods=["GET"], tags=["workspace"])
api_router.include_router(student_memory_graph.router, prefix="/workspace", tags=["workspace"])
api_router.include_router(workflow_admin.router, prefix="/workflow-admin", tags=["workflow-admin"])
api_router.include_router(content_templates.teacher_router, prefix="/workflow-admin", tags=["content-templates"])

api_router.include_router(workflow_blueprints.router, prefix="/workflow-templates", tags=["workflow-templates"])

api_router.include_router(model_connections.router, prefix="/workflow-admin/model-connections", tags=["model-connections"])

api_router.include_router(manual_reviews.router, prefix="/workflow-admin", tags=["manual-reviews"])
api_router.include_router(bot.router, prefix="/bot", tags=["bot-integration"])
api_router.include_router(bot_documents.router, prefix="/bot", tags=["bot-integration"])
api_router.include_router(bot_group_flows.router, prefix="/bot", tags=["bot-integration"])
api_router.include_router(bot_group_flows.teacher_router, prefix="/workflow-admin", tags=["workflow-admin"])

# Keep old deployments with a newer task-workspace frontend graceful. The
# complete private-task router, when installed, owns this endpoint. Otherwise
# report the feature as unavailable instead of returning a noisy 404.
if not any(getattr(route, "path", "") == "/tasks/availability" for route in api_router.routes):
    def _tasks_availability_unavailable():
        return {
            "enabled": False,
            "driveEnabled": False,
            "visibilityEnabled": False,
            "memoryEnabled": False,
        }

    api_router.add_api_route(
        "/tasks/availability", _tasks_availability_unavailable, methods=["GET"]
    )
