import json

import pytest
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


def test_legacy_storage_alias_is_not_an_authorization_identity() -> None:
    actor = unified_teacher()

    require_review_capability(actor)
    require_export_capability(actor)

    assert export_owner_key(actor) == 17
    assert not reviewer_authorized_for_flow({"owner_id": "17", "visibility": "private"},
                                            {"accountId": 17})
    assert reviewer_authorized_for_flow({
        "owner_id": "17", "visibility": "private", "publisher_user_id": actor["userId"],
        "publisher_user_generation": actor["userGeneration"],
    }, actor)


@pytest.mark.parametrize("guard", [require_review_capability, require_export_capability])
def test_unified_student_has_the_same_review_and_export_capabilities(guard) -> None:
    guard(unified_student())

    assert export_owner_key(unified_student()) == "user-student-1"
    assert reviewer_authorized_for_flow(
        {"owner_id": "user-student-1", "visibility": "private",
         "publisher_user_id": "user-student-1", "publisher_user_generation": "generation-1"}, unified_student(),
    )
def test_organization_member_is_authorized_only_by_published_flow_acl():
    reviewer = {**unified_teacher(), "accountId": 99}
    flow = {"owner_id": "17", "visibility": "organization", "visibility_org_ids_json": '["org-parent"]',
            "include_descendants": 1}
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


