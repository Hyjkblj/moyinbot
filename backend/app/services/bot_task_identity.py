"""Internal binding credentials for the shared receiver task runtime."""
from fastapi import HTTPException

from app.core.extension_state import StateConflict, StateUnavailable, subject_key
from app.repositories import users
from app.services.bot_integration import BotBindingError, check_binding


def receiver_record(identity: dict) -> dict:
    """Only called with the server-resolved identity of a signed Bot request."""
    return {
        "authenticationMethod": "bot_binding",
        "userId": identity.get("moyinUserId"),
        "userGeneration": identity.get("moyinUserGeneration"),
        "accountType": identity.get("role"),
        "accountId": identity.get("accountId"),
        "botAuthorization": dict(identity),
    }


def recheck_receiver(connection, record):
    """Recheck binding, mapping and account restrictions in the action snapshot."""
    from app.services.user_identity import _context, _require_unrestricted

    try:
        kind, number = record["accountType"], record["accountId"]
        auth = record["botAuthorization"]
        if (kind not in users.ACCOUNT_TYPES or type(number) is not int
                or not record.get("userId") or not record.get("userGeneration")
                or not auth.get("bindingGeneration")
                or (auth.get("role"), auth.get("accountId"), auth.get("moyinUserId"), auth.get("moyinUserGeneration"))
                != (kind, number, record["userId"], record["userGeneration"])):
            raise ValueError("invalid binding credential")
        subject = subject_key(kind, number, connection)
        row = users.account_row(connection, kind, number)
        if (row["user_id"], row["user_generation"]) != (record["userId"], record["userGeneration"]):
            raise ValueError("canonical generation changed")
        users.resolve_mapping(record["userId"], record["userGeneration"], subject)
        binding = check_binding(auth["bindingId"], kind, number, auth["boundAt"], _authorization=auth)
        if (binding["subjectKey"] != subject
                or (binding["moyinUserId"], binding["moyinUserGeneration"])
                != (record["userId"], record["userGeneration"])):
            raise ValueError("binding subject changed")
        # A Bot binding is not a password-authenticated administrator session.
        account = {**dict(row), "auth_method": "bot_binding"}
        context = _context({**record, "subjectKey": subject}, kind, account, connection)
        _require_unrestricted(context)
        return context
    except StateUnavailable as exc:
        raise HTTPException(503, "机器人身份暂不可用") from exc
    except (BotBindingError, StateConflict, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(403, "用户绑定或代次已变化，请重新获取身份") from exc
