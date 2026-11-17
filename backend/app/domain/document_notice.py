"""Deterministically attach import originals to a native entry announcement."""
from copy import deepcopy

from app.domain.workflow import validate_flow_config

TITLE = "阅读通知与下载原文"


def notice_config(config, documents, asset_ids, summary=""):
    """Keep all business dependencies; prepend/reuse an actual DAG entry.

    Asset IDs and documents must be server-owned, never model-generated links.
    This is applied only to a newly saved workspace, not existing workflows.
    """
    result = deepcopy(config)
    nodes, edges = result["nodes"], result["edges"]
    incoming = {edge["target"] for edge in edges}
    roots = [node for node in nodes if node["id"] not in incoming]
    if not roots:
        raise ValueError("流程缺少有效入口，请重新校验候选")
    notice = roots[0] if len(roots) == 1 and roots[0]["kind"] == "announcement" else None
    if notice is None:
        used = {node["id"] for node in nodes}
        key = "source-notice"
        while key in used:
            key += "-n"
        notice = {
            "id": key, "kind": "announcement", "title": TITLE,
            "requirement": summary or "请阅读通知和原文附件，按后续节点要求完成。",
            "infoFields": [], "status": "disabled", "x": 220, "y": 100,
            "auditScriptName": "", "auditScriptType": "none", "scanAuditEnabled": False,
            "startAt": None, "deadlineAt": None, "fileExtensions": "", "fileLimitMb": "",
        }
        for node in nodes:
            node["y"] = node.get("y", 100) + 260
    else:
        notice["title"] = TITLE
    # Keep references authored by code out of the model contract.
    links = []
    for document, asset_id in zip(documents, asset_ids, strict=True):
        label = document["fileName"].replace("[", "［").replace("]", "］").replace("\\", "＼")
        label = " ".join(label.splitlines())
        links.append(f"[{label}](asset://{asset_id})")
    notice["requirement"] = notice.get("requirement", "").rstrip() + "\n\n原文附件：\n\n" + "\n\n".join(links)
    result["nodes"] = [notice, *(node for node in nodes if node is not notice)]
    used_edges = {edge["id"] for edge in edges}
    for root in roots:
        if root is notice:
            continue
        key = "source-link"
        while key in used_edges:
            key += "-n"
        used_edges.add(key)
        edges.append({"id": key, "source": notice["id"], "target": root["id"],
                      "sourcePort": "bottom", "targetPort": "top"})
    validate_flow_config(result, require_publishable=True)
    return result, notice["id"]
