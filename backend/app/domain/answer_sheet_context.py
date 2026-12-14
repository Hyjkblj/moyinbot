"""Server-owned visibility receipts. Student payloads never contain these fields."""

from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json

from app.domain.answer_sheet_rules import SourceCatalog, preview_rules


def content_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def capture_context(node: dict, answers: dict, forms: dict) -> dict:
    sheet = node["answerSheet"]
    if "displayRules" not in sheet:
        return {}
    result = preview_rules(
        sheet["displayRules"],
        SourceCatalog(sheet["questions"], sheet.get("displaySources", [])),
        answers,
        forms,
    )
    return {
        "conditionVersion": 1,
        "ruleHash": content_hash(sheet),
        "visibleIds": result["visibleIds"],
        "sourceHashes": {key: content_hash(value) for key, value in forms.items()},
        "evaluatedAt": datetime.now(UTC).isoformat(),
    }


def grading_projection(node: dict, key: dict, payload: dict, context: dict) -> tuple:
    from app.domain.answer_sheet import AnswerSheetConfigError

    sheet = node["answerSheet"]
    ids = context.get("visibleIds")
    order = [q["id"] for q in sheet["questions"]]
    if (
        context.get("conditionVersion") != 1
        or context.get("ruleHash") != content_hash(sheet)
        or not isinstance(ids, list)
        or not ids
        or any(not isinstance(i, str) for i in ids)
        or len(set(ids)) != len(ids)
        or ids != [i for i in order if i in ids]
    ):
        raise AnswerSheetConfigError("答题卡显示快照无效，请刷新或联系教师")
    projected = deepcopy(node)
    config = projected["answerSheet"]
    config.pop("displayRules")
    config.pop("displaySources", None)
    config["questions"] = [q for q in config["questions"] if q["id"] in ids]
    private = {**key, "answers": {i: key["answers"][i] for i in ids}}
    return (
        projected,
        private,
        {"answers": {i: v for i, v in payload["answers"].items() if i in ids}},
    )
