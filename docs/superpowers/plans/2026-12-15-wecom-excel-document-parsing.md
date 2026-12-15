# 企业微信群 Excel 附件解析 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让企业微信群机器人从最近群文件和实时附件中读取 .xlsx/.xls，并通过现有签名文档接口提取 Excel 内容。

**Architecture:** 插件侧维护统一的 Excel 扩展名集合，用于文件名提取、CLI 历史筛选和实时附件校验。后端复用现有 openpyxl/xlrd 依赖，在签名接口中接收 Excel 后返回有界证据块。流程草稿入口保持现有文件类型策略。

**Tech Stack:** Python 3.11, FastAPI, openpyxl, xlrd, pytest.

**Spec:** docs/superpowers/specs/2026-12-15-wecom-excel-document-design.md

## Global Constraints

- 保留现有 50 MiB 附件上限和有界正文上下文。
- Excel 只读取可见工作表和非空单元格。
- 公式不得执行。
- 复用已声明的 openpyxl 与 xlrd 依赖。
- 不增加数据库结构，不改变流程草稿入口。

## Review Focus

- 含多个工作表的 xlsx 必须保留工作表与行定位。
- 带公式单元格不能触发公式计算。
- 损坏的 xlsx、xls 和路径型文件名必须进入现有错误路径。
- 群文件问题中写明 Excel 完整文件名时必须精确筛选。
- DOCX 和 PDF 的既有行为必须继续工作。

### Task 1: Extend the backend signed parser

**Files:**
- Modify: backend/app/services/flow_document_parser.py
- Test: backend/tests/test_bot_documents.py

- [x] Add xlsx/xls validation and bounded row extraction.
- [x] Preserve worksheet and row locations without evaluating formulas.
- [x] Add generated xlsx API coverage and malformed-file rejection.
- [x] Run focused backend parser tests (18 passed).

### Task 2: Extend the WeCom group attachment bridge

**Files:**
- Modify: integrations/astrbot_plugin_moyin/wecom_group_files.py
- Modify: integrations/astrbot_plugin_moyin/group_documents.py
- Modify: integrations/astrbot_plugin_moyin/main.py
- Test: integrations/tests/test_wecom_group_files.py
- Test: integrations/tests/test_group_documents.py

- [x] Centralize supported group extensions including xlsx and xls.
- [x] Update filename extraction, CLI history filtering, real-time attachment validation, and user-facing errors.
- [x] Add Excel selection coverage while preserving exact matching.
- [x] Run focused integration tests (50 passed).

### Task 3: Review and checkpoint

- [x] Run focused backend and integration tests.
- [x] Run lint on modified Python files.
- [x] Inspect the diff for unintended scope.
- [x] Create the completion checkpoint commit.
- [x] Restart the local development service and verify health (API health ok, frontend 200).
- [x] Final verification disabled bytecode and the pytest cache provider; pre-existing cache directories were left intact.
