import json

import pytest
from fastapi import HTTPException

from app.api.routes.export_jobs import export_owner_key, require_export_capability
from app.api.routes.manual_reviews import require_review_capability
from app.repositories.manual_reviews import reviewer_authorized_for_flow
from app.repositories.file_reviews import decide_file_review
from app.repositories.manual_reviews import ManualReviewConflict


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
    assert reviewer_authorized_for_flow({"owner_id": "17", "visibility": "private"},
                                        {"accountId": 17})


@pytest.mark.parametrize("guard", [require_review_capability, require_export_capability])
def test_unified_receiver_is_rejected_from_teacher_management(guard) -> None:
    with pytest.raises(HTTPException) as raised:
        guard(unified_student())

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "UNSUPPORTED_CAPABILITY"
    assert raised.value.detail["diagnostics"][0]["mappingState"] == "resolved"
def test_organization_member_is_authorized_only_by_published_flow_acl():
    reviewer = {**unified_teacher(), "accountId": 99}
    flow = {"owner_id": "17", "visibility": "organization", "visibility_org_ids_json": '["org-parent"]'}
    scope = {"directIds": ["org-child"], "ancestorIds": ["org-parent"]}
    assert reviewer_authorized_for_flow(flow, reviewer, organization_scope=scope)
    assert not reviewer_authorized_for_flow(
        {**flow, "visibility_org_ids_json": '["org-other"]'}, reviewer, organization_scope=scope,
    )
    assert not reviewer_authorized_for_flow(
        {**flow, "visibility": "private"}, reviewer, organization_scope=scope,
    )


class _ExistingReviewConnection:
    def __init__(self, row):
        self.row = row

    def execute(self, sql, params=()):
        class Result:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

        return Result(self.row)


def test_manual_review_operation_replays_exact_decision_and_rejects_mismatch():
    snapshot = {"sources": [{"submissionId": "submission-1"}], "passed": True}
    existing = {"id": "review-1", "evidence_hash": "e" * 64,
                "evidence_snapshot": json.dumps(snapshot), "remark": "通过",
                "created_at": "2026-12-23T00:00:00Z"}
    connection = _ExistingReviewConnection(existing)
    row = {"id": "node-1"}
    replay = decide_file_review(connection, row, {}, {}, "approved", 17,
                                "e" * 64, "通过", 0, True, "operation-1")
    assert replay == ("approved", "submission-1", "review-1", "2026-12-23T00:00:00Z")
    with pytest.raises(ManualReviewConflict):
        decide_file_review(connection, row, {}, {}, "approved", 17,
                           "e" * 64, "改写", 0, True, "operation-1")


