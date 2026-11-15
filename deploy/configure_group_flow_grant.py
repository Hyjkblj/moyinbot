#!/usr/bin/env python3
"""Authorize one exact group sender to create a teacher-owned fixed draft."""

from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--group-id", required=True)
    parser.add_argument("--sender-id", required=True)
    parser.add_argument("--class-name", required=True)
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    root = args.root.expanduser().resolve(strict=True)
    config = json.loads((root / "astrbot/data/config/astrbot_plugin_moyin_config.json").read_text("utf-8-sig"))
    url = httpx.URL(config["moyin_base_url"])
    if url.host not in {"127.0.0.1", "localhost", "::1"} or url.scheme not in {"http", "https"}:
        raise SystemExit("STOP: 请在服务器通过回环地址的 Moyin 后端执行授权")
    mapping = args.group_id + "="
    if not any(str(v).startswith(mapping) for v in config.get("group_document_cli_groups", [])):
        raise SystemExit("STOP: 此群尚未配置已核实的 CLI 文件映射")
    print("授权范围：指定群、发送者与班级，仅建立草稿，不自动发布。")
    print("group_id=" + args.group_id)
    print("sender_id=" + args.sender_id)
    print("class_name=" + args.class_name)
    name = input("经办教师姓名：").strip()
    employee = input("经办教师工号：").strip()
    password = getpass.getpass("教师密码（不显示）：")
    with httpx.Client(base_url=str(url), timeout=30, trust_env=False, follow_redirects=False) as client:
        response = client.post("/api/auth/teacher/login", json={"name": name, "employeeNo": employee, "password": password})
        password = ""
        if response.status_code != 200:
            raise SystemExit("STOP: 教师登录失败，请核对账号或先修改初始密码")
        payload = {"channelId": config["channel_id"], "adapterId": config["adapter_id"],
                   "groupId": args.group_id, "senderId": args.sender_id,
                   "classNames": [args.class_name], "enabled": not args.revoke}
        response = client.put("/api/workflow-admin/group-flow-grants", json=payload)
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", "授权请求失败")
            except ValueError:
                detail = "授权请求失败"
            raise SystemExit("STOP: " + str(detail)[:300])
    print("GROUP_FLOW_GRANT_REVOKED" if args.revoke else "GROUP_FLOW_GRANT_SAVED")
    print("FLOWS_CREATED=0; MESSAGES_SENT=0")


if __name__ == "__main__":
    main()
