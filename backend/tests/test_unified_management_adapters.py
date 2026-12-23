import pytest
from fastapi import HTTPException

from app.api.routes.export_jobs import export_owner_key, require_export_capability
from app.api.routes.manual_reviews import require_review_capability


def unified_teacher() -> dict[str, object]:
    return {
        "userId": "user-teacher-1",
        "userGeneration": "generation-1",
        "accountType": "teacher",
        "accountId": 17,
        "accountStatus": "active",
    }


def unified_student() -> dict[str, object]:
    return {
        "userId": "user-student-1",
        "userGeneration": "generation-1",
        "accountType": "student",
        "accountId": 23,
        "accountStatus": "active",
    }


def test_unified_teacher_reuses_mapped_management_owner() -> None:
    actor = unified_teacher()

    require_review_capability(actor)
    require_export_capability(actor)

    assert export_owner_key(actor) == 17


@pytest.mark.parametrize("guard", [require_review_capability, require_export_capability])
def test_unified_receiver_is_rejected_from_teacher_management(guard) -> None:
    with pytest.raises(HTTPException) as raised:
        guard(unified_student())

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "UNSUPPORTED_CAPABILITY"
    assert raised.value.detail["diagnostics"][0]["mappingState"] == "resolved"
