"""Resource permissions for the unified task workbench."""


class TaskError(ValueError):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        diagnostics: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.diagnostics = diagnostics or []


def task_not_found() -> TaskError:
    return TaskError(404, "RESOURCE_NOT_FOUND", "任务或相关记录不存在")


def can_manage_task(task, user: dict) -> bool:
    return (
        task["publisher_user_id"] == user["userId"]
        and task["publisher_user_generation"] == user["userGeneration"]
    )


def may_show_publisher_result(node: dict) -> bool:
    # Old nodes are handled by their existing authorization and export policy.
    return node.get("resultVisibility") == "publisher_and_receiver"


def require_revision(expected: int | None, actual: int) -> None:
    if expected is None:
        raise TaskError(428, "REVISION_REQUIRED", "请先读取当前修订号")
    if expected != actual:
        raise TaskError(409, "REVISION_CONFLICT", "内容或权限已更新，请刷新后重试")
