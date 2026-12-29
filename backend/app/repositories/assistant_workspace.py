"""Minimal authorized homepage flow facts, without runtime advancement or model access."""
from __future__ import annotations

import re

from app.repositories.assistant_context import AssistantAccessError, _owned_flow, readonly
from app.repositories.flow_roster import student_roster_match_sql
from app.repositories.student_progress import _VISIBLE

PAGE_SIZE = 20
DEICTIC = re.compile(r"这个(?:流程|任务)|这一个(?:流程|任务)|该流程|它(?:的|现在|是否)|(?:当前|现在|刚才|上述)(?:的|这个)?流程")


def wants_flows(question: str) -> bool:
    if re.search(r"流程图|工作流(?:是什么|原理|概念)|什么是.*流程|流程.*(?:的定义|的概念|怎么设计)", question):
        return False
    return bool(re.search(r"流程|待办|作业|进度|填写提醒|联调", question)
                and re.search(r"哪些|多少|有没有|还有|完成|填写|提交|查|进度|状态|现在|当前|这个|联调|我.*流程", question))


def _relation(audience: str, account_id: int):
    if audience == "student":
        return ("""WITH scoped AS (SELECT DISTINCT f.id AS flowId,f.name AS flowName,
            v.id AS versionId,COALESCE(i.status,'not_entered') AS status,v.published_at AS publishedAt
            """ + _VISIBLE + """ AND a.id=? AND (i.id IS NULL OR i.status IN ('in_progress','completed')))
            """, (account_id,))
    return (f"""WITH versions AS (
        SELECT f.id AS flowId,f.name AS flowName,v.id AS versionId,v.published_at AS publishedAt
        FROM flows f JOIN flow_versions v ON v.flow_id=f.id
        JOIN teacher_accounts t ON t.id=f.owner_id AND t.status='active'
        WHERE f.owner_id=? AND f.kind='normal' AND f.status!='archived' AND v.status='published'
        AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv
                          WHERE vv.flow_id=f.id AND vv.status='published')
        ), roster AS (
        SELECT v.versionId,COUNT(DISTINCT a.id) AS participantCount FROM versions v
        JOIN flow_roster_entries r ON r.flow_id=v.flowId AND r.status='active'
        JOIN student_accounts a ON {student_roster_match_sql()}
            AND a.status='active' AND a.account_kind='normal' GROUP BY v.versionId
        ), instances AS (
        SELECT v.versionId,
            COUNT(DISTINCT CASE WHEN i.status='completed' THEN a.id END) AS completedCount,
            COUNT(DISTINCT CASE WHEN i.status='in_progress' THEN a.id END) AS inProgressCount
        FROM versions v JOIN flow_instances i ON i.flow_version_id=v.versionId
        JOIN student_accounts a ON a.id=i.student_account_id AND a.status='active' AND a.account_kind='normal'
        WHERE i.status IN ('in_progress','completed')
        AND EXISTS(SELECT 1 FROM flow_roster_entries r WHERE r.flow_id=v.flowId AND r.status='active'
                   AND {student_roster_match_sql()})
        AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions p WHERE p.flow_instance_id=i.id)
        GROUP BY v.versionId
        ), scoped AS (
        SELECT v.*,COALESCE(r.participantCount,0) AS participantCount,
            COALESCE(i.completedCount,0) AS completedCount,COALESCE(i.inProgressCount,0) AS inProgressCount,
            CASE WHEN r.participantCount>0 AND r.participantCount=i.completedCount
                 THEN 'completed' ELSE 'in_progress' END AS status
        FROM versions v LEFT JOIN roster r ON r.versionId=v.versionId
        LEFT JOIN instances i ON i.versionId=v.versionId)
        """, (str(account_id),))


def _canonical_relation(owner):
    from app.repositories.assistant_scope import MEMBER_INSTANCE, MEMBERS, publisher_scope
    predicate, publisher_params = publisher_scope(owner)
    pair_key = f"user:{owner['userId']}:{owner['userGeneration']}"
    return (MEMBERS + f""", published AS (
        SELECT f.id AS flowId,f.name AS flowName,v.id AS versionId,v.published_at AS publishedAt
        FROM flows f JOIN flow_versions v ON v.flow_id=f.id
        WHERE {predicate} AND f.kind='normal' AND f.status!='archived' AND v.status='published'
          AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv WHERE vv.flow_id=f.id AND vv.status='published')
    ), counts AS (
        SELECT p.versionId,COUNT(DISTINCT m.member_key) AS participantCount,
          COUNT(DISTINCT CASE WHEN i.status='completed' THEN m.member_key END) AS completedCount,
          COUNT(DISTINCT CASE WHEN i.status='in_progress' THEN m.member_key END) AS inProgressCount
        FROM published p LEFT JOIN members m ON m.flow_id=p.flowId
        LEFT JOIN flow_instances i ON i.flow_version_id=p.versionId AND {MEMBER_INSTANCE}
          AND i.status IN ('in_progress','completed')
          AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions x WHERE x.flow_instance_id=i.id)
        GROUP BY p.versionId
    ), scoped AS (
        SELECT DISTINCT f.id AS flowId,f.name AS flowName,v.id AS versionId,v.published_at AS publishedAt,
          COALESCE(i.status,'not_entered') AS status,'receiver' AS responsibility,i.id AS instanceId,
          NULL AS participantCount,NULL AS completedCount,NULL AS inProgressCount
        FROM members m JOIN flows f ON f.id=m.flow_id AND f.status='published' AND f.kind='normal'
        JOIN flow_versions v ON v.flow_id=f.id AND v.status='published'
          AND v.version_no=(SELECT MAX(vv.version_no) FROM flow_versions vv WHERE vv.flow_id=f.id AND vv.status='published')
        LEFT JOIN flow_instances i ON i.flow_version_id=v.id AND {MEMBER_INSTANCE}
        WHERE m.member_key=? AND (i.id IS NULL OR i.status IN ('in_progress','completed'))
          AND NOT EXISTS(SELECT 1 FROM flow_preview_sessions x WHERE x.flow_instance_id=i.id)
        UNION ALL
        SELECT p.flowId,p.flowName,p.versionId,p.publishedAt,
          CASE WHEN c.participantCount>0 AND c.participantCount=c.completedCount THEN 'completed' ELSE 'in_progress' END,
          'publisher',NULL,c.participantCount,c.completedCount,c.inProgressCount
        FROM published p JOIN counts c ON c.versionId=p.versionId
    ) """, (*publisher_params, pair_key))


def _name(row):
    return str(row["flowName"]).replace("\n", " ").replace("\r", " ")[:200]


def _value(row, audience):
    responsibility = dict(row).get("responsibility")
    if responsibility == "receiver" or responsibility is None and audience == "student":
        return {"completed": "已完成", "in_progress": "尚未完成", "not_entered": "尚未进入，未完成"}[row["status"]]
    participants, completed, progress = row["participantCount"], row["completedCount"], row["inProgressCount"]
    if not participants:
        return "当前有效参与人数为 0，不能标记全员完成"
    label = "全员已完成；" if completed == participants else "尚未全员完成；"
    return f"{label}已完成 {completed}/{participants} 人，已进入未完成 {progress} 人，未进入 {participants - completed - progress} 人"


def workspace_snapshot(context: dict, audience: str, account_id: int, question: str,
                       history: list[dict], *, user_id: str | None = None,
                       user_generation: str | None = None) -> dict | None:
    owner = None
    if user_id is not None or user_generation is not None:
        from app.repositories.assistant_scope import actor
        with readonly() as (db, _deadline):
            try:
                owner = actor(db, account_id, user_id, user_generation)
            except (ValueError, KeyError) as exc:
                raise AssistantAccessError("账号主体已失效") from exc
    business_question = wants_flows(question)
    name_followup = len(question.strip()) <= 200 and any(
        item["role"] == "user" and wants_flows(item["content"]) for item in history[-4:])
    if not business_question and not name_followup and len(question.strip()) > 200:
        return None
    relation, params = _canonical_relation(owner) if owner else _relation(audience, account_id)
    with readonly() as (db, _deadline):
        exact_name = []
        if not business_question and not name_followup:
            exact_name = db.execute(relation + "SELECT * FROM scoped WHERE flowName=? ORDER BY flowId LIMIT 3",
                                    (*params, question.strip())).fetchall()
            if not exact_name:
                return None
        hint = None
        unpublished = None
        if (owner or audience == "teacher") and context.get("currentFlowId"):
            owned = _owned_flow(db, context["currentFlowId"], owner or account_id)
            hint = owned["id"]
            unpublished = owned["name"]
        elif owner and context.get("currentInstanceId"):
            current = db.execute(relation + "SELECT flowId FROM scoped WHERE instanceId=? AND responsibility='receiver' LIMIT 1",
                                 (*params, context["currentInstanceId"])).fetchone()
            if current is None:
                raise AssistantAccessError("当前流程不存在或无权访问")
            hint = current["flowId"]
        elif audience == "student" and context.get("currentInstanceId"):
            current = db.execute(relation + """SELECT s.flowId FROM scoped s JOIN flow_instances i
                ON i.flow_version_id=s.versionId WHERE i.id=? AND i.student_account_id=?
                AND i.status IN ('in_progress','completed')""",
                (*params, context["currentInstanceId"], account_id)).fetchone()
            if current is None:
                raise AssistantAccessError("当前流程不存在或无权访问")
            hint = current["flowId"]

        def named(text):
            exact = db.execute(relation + "SELECT * FROM scoped WHERE flowName=? ORDER BY flowId LIMIT 3",
                               (*params, text.strip())).fetchall()
            if exact:
                return exact
            return db.execute(relation + """SELECT * FROM scoped WHERE length(flowName)>=2
                AND flowName NOT IN ('流程','任务','作业','待办','进度')
                AND instr(?,flowName)>0 ORDER BY length(flowName) DESC,flowId LIMIT 3""",
                (*params, text)).fetchall()

        list_intent = bool(re.search(r"哪些|列出|列表|多少个|几个流程|所有.*流程|全部.*流程", question))
        matches = [] if list_intent else exact_name or named(question)
        if not business_question and not matches:
            return None
        deictic = not list_intent and bool(DEICTIC.search(question))
        if not matches and deictic and hint:
            matches = db.execute(relation + "SELECT * FROM scoped WHERE flowId=? LIMIT 2", (*params, hint)).fetchall()
            if not matches and unpublished is not None:
                return {"answer": f"“{str(unpublished)[:200]}”目前没有有效发布版本，尚无用户完成情况可统计。",
                        "items": [], "total": 0, "selection": ["unpublished", hint]}
        if not matches and deictic and not hint:
            for item in reversed(history[-4:]):
                if item["role"] == "user":
                    matches = named(item["content"])
                    if matches:
                        break
        if owner and len(matches) > 1 and len({row["flowId"] for row in matches}) == 1:
            return {"answer": f"“{_name(matches[0])}”：\n" + "\n".join(
                ("本人办理：" if row["responsibility"] == "receiver" else "本人发布：") + _value(row, "user")
                for row in matches), "items": [dict(row) for row in matches], "total": len(matches),
                "selection": ["flow", matches[0]["flowId"]]}
        if len(matches) > 1:
            return {"answer": "找到多个可见流程，请补充要查看的流程名称或在对应页面询问：\n"
                              + "\n".join("- " + _name(row) for row in matches),
                    "items": [dict(row) for row in matches], "total": len(matches), "selection": ["ambiguous"]}
        if matches:
            row = dict(matches[0])
            return {"answer": f"“{_name(row)}”：{_value(row, audience)}。",
                    "items": [row], "total": 1, "selection": ["flow", row["flowId"]]}
        if deictic and re.search(r"这个流程|当前流程|现在.*流程|该流程", question):
            return {"answer": "当前没有明确选定的流程。请告诉我流程名称，我会直接查询你有权查看的当前状态。",
                    "items": [], "total": 0, "selection": ["no-focus"]}
        incomplete = bool(re.search(r"(?:未|没|尚未|还未|还没|没有).{0,6}完成|待办|没做|没填", question))
        completed = not incomplete and bool(re.search(r"完成[了的]|已[经全]*完成|都.*完成|全部.*完成|全员.*完成", question))
        condition = "status!='completed'" if incomplete else "status='completed'" if completed else "1=1"
        total = db.execute(relation + "SELECT COUNT(*) FROM scoped WHERE " + condition, params).fetchone()[0]
        rows = db.execute(relation + "SELECT * FROM scoped WHERE " + condition
                          + " ORDER BY publishedAt DESC,flowId LIMIT ?", (*params, PAGE_SIZE)).fetchall()
        items = [dict(row) for row in rows]
        roles = {row["responsibility"] for row in db.execute(
            relation + "SELECT DISTINCT responsibility FROM scoped LIMIT 2", params)} if owner else set()
    mixed = owner and len(roles) > 1
    receiver_view = roles == {"receiver"} if owner and roles else audience == "student"
    if mixed or receiver_view:
        title = "未完成" if incomplete else "已完成" if completed else "当前可见"
        answer = (f"你当前有 {total} 项{title}流程职责。" if mixed
                  else f"你当前有 {total} 个{title}流程。")
    else:
        if incomplete:
            answer = f"你当前有 {total} 个流程尚未全员完成。"
        elif completed:
            answer = f"你当前有 {total} 个流程已由全部有效参与用户完成。"
        else:
            answer = f"你当前有 {total} 个可见的已发布流程。"
    if items:
        answer += "\n" + "\n".join(
            f"- {_name(row)}" + ("（本人办理）" if row.get("responsibility") == "receiver" else
                                "（本人发布）" if row.get("responsibility") == "publisher" else "")
            + f"：{_value(row, 'user' if owner else audience)}。" for row in items)
    if total > len(items):
        answer += f"\n以上显示前 {len(items)} 个；可继续告诉我具体流程名称查询，不代表其余流程不存在。"
    answer += "\n完成按当前有效流程状态统计，提交后待审核仍可能未完成。"
    return {"answer": answer, "items": items, "total": total, "selection": ["list", condition]}
