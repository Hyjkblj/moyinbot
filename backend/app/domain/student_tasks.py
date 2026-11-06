"""Student-centred task compilation from a reviewed Moyin flow."""
from copy import deepcopy
from typing import Any


def requirements_from_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn executable nodes into small, student-facing requirements."""
    result = []
    for node in config.get("nodes", []):
        kind = node.get("kind")
        if kind in {"branch", "or_gate"}:
            continue
        task_kind = {
            "form": "form", "file": "upload", "confirmation": "confirm",
            "announcement": "notice",
        }.get(kind)
        if task_kind is None:
            continue
        result.append({
            "id": str(node["id"]),
            "title": str(node.get("title") or node["id"]),
            "instruction": str(node.get("requirement") or "请按流程完成此项"),
            "kind": task_kind,
            "required": True,
            "deadline": node.get("deadlineAt"),
            "fields": deepcopy(node.get("infoFields", [])) if kind == "form" else [],
            "fileExtensions": node.get("fileExtensions") if kind in {"file", "confirmation"} else None,
            "reviewRequired": bool(node.get("fileReviewSteps")),
        })
    return result


def compile_student_task_plan(config: dict[str, Any], students: list[dict[str, Any]],
                             *, source: str = "flow") -> dict[str, Any]:
    requirements = requirements_from_config(config)
    plans = []
    for student in students:
        plans.append({
            "studentId": student.get("studentId") or student.get("studentNo"),
            "studentNo": student.get("studentNo"),
            "name": student.get("name"),
            "tasks": [
                {**requirement, "status": "todo", "source": source}
                for requirement in requirements
            ],
            "conflicts": [],
            "unresolvedQuestions": [],
        })
    return {
        "schemaVersion": "student-task-plan-1.0",
        "studentCount": len(plans),
        "taskCount": sum(len(plan["tasks"]) for plan in plans),
        "students": plans,
    }
