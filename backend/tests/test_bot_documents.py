"""Verify signed attachment bytes against the real existing document parser."""

import asyncio
import hashlib
import importlib.util
import sys
import time
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.routes.bot_documents import router
from app.core.config import SuperAdminConfig, settings
from app.core.database import initialize_database
from app.core.extension_state import shutdown_existing
from app.services.bot_request_auth import create_bot_signature

KEY = "document-test-key-at-least-thirty-two-bytes"
PATH = "/api/bot/documents/parse"


def docx_bytes():
    word = Document()
    word.add_heading("文件接收测试 DEMO-4821", 1)
    word.add_paragraph("请在周五之前提交课程材料。")
    row = word.add_table(rows=1, cols=2).rows[0]
    row.cells[0].text, row.cells[1].text = "姓名", "学号"
    output = BytesIO()
    word.save(output)
    return output.getvalue()


def xlsx_bytes():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "通知"
    sheet.append(["事项", "截止时间"])
    sheet.append(["课程材料", "周五之前"])
    sheet["C2"] = "=1+1"
    workbook.create_sheet("说明").append(["请按通知填写"])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def xls_bytes():
    import xlwt

    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("名单")
    sheet.write(0, 0, "姓名")
    sheet.write(0, 1, "提交要求")
    sheet.write(1, 0, "林同学")
    sheet.write(1, 1, "周五前提交")
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def headers(target, data, *, platform="wecom_ai_bot"):
    timestamp, nonce = str(int(time.time())), uuid.uuid4().hex
    return {
        "Content-Type": "application/octet-stream",
        "X-WeCom-Corp-Id": "test-channel",
        "X-WeCom-User-Id": "unbound-publisher",
        "X-WeCom-Platform": platform,
        "X-Moyin-Bot-Timestamp": timestamp,
        "X-Moyin-Bot-Nonce": nonce,
        "X-Moyin-Bot-Signature": create_bot_signature(
            "POST", target, data, "test-channel", "unbound-publisher", platform,
            timestamp, nonce, KEY,
        ),
    }


@pytest.fixture(scope="module")
def document_client(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        root = tmp_path_factory.mktemp("signed-documents")
        patch.setattr(settings, "database_path", str(root / "isolated.db"))
        patch.setattr(settings, "storage_root", str(root))
        patch.setattr(settings, "bot_api_key", KEY)
        patch.setattr(settings, "super_admins", [
            SuperAdminConfig(name="test-admin", account="00001", password="Pass1234"),
        ])
        initialize_database()
        app = FastAPI()
        app.include_router(router, prefix="/api/bot")
        try:
            with TestClient(app) as client:
                yield client, app
        finally:
            shutdown_existing()


def test_real_docx_parses_heading_paragraph_and_table_without_database_writes(document_client):
    client, _ = document_client
    original = Path(settings.database_path).read_bytes()
    data = docx_bytes()
    target = PATH + "?" + urlencode({"filename": "通知 材料.docx"})
    signed = headers(target, data)
    result = client.post(target, headers=signed, content=data)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["sizeBytes"] == len(data)
    assert "DEMO-4821" in body["blocks"][0]["text"]
    assert any(block["type"] == "table" and "姓名 | 学号" in block["text"] for block in body["blocks"])
    assert Path(settings.database_path).read_bytes() == original
    assert result.headers["cache-control"] == "no-store"
    assert client.post(target, headers=signed, content=data).status_code == 409


def test_real_text_pdf_is_extracted(document_client):
    import fitz

    client, _ = document_client
    with fitz.open() as pdf:
        pdf.new_page().insert_text((72, 72), "DEMO-4821 submission before Friday")
        data = pdf.tobytes()
    target = PATH + "?filename=notice.pdf"
    response = client.post(target, content=data, headers=headers(target, data))
    assert response.status_code == 200, response.text
    assert "before Friday" in response.json()["blocks"][0]["text"]


def test_real_xlsx_is_extracted_with_sheet_row_and_formula_text(document_client):
    client, _ = document_client
    data = xlsx_bytes()
    target = PATH + "?filename=notice.xlsx"
    response = client.post(target, content=data, headers=headers(target, data))
    assert response.status_code == 200, response.text
    blocks = response.json()["blocks"]
    assert any("工作表：通知" in block["text"] and "课程材料" in block["text"] for block in blocks)
    assert any("工作表：说明" in block["text"] and "请按通知填写" in block["text"] for block in blocks)
    assert any("C2==1+1" in block["text"] for block in blocks)
    assert all(block["locator"].startswith("工作表 ") for block in blocks)


def test_real_xls_is_extracted_with_sheet_and_cell_locations(document_client):
    client, _ = document_client
    data = xls_bytes()
    target = PATH + "?" + urlencode({"filename": "名单.xls"})
    response = client.post(target, content=data, headers=headers(target, data))
    assert response.status_code == 200, response.text
    blocks = response.json()["blocks"]
    assert any("工作表：名单" in block["text"] and "林同学" in block["text"] for block in blocks)
    assert any("B2=周五前提交" in block["text"] for block in blocks)


@pytest.mark.parametrize("change", ["unsigned", "body", "filename", "platform"])
def test_missing_or_tampered_signature_is_rejected(document_client, change):
    client, _ = document_client
    data = docx_bytes()
    target = PATH + "?filename=notice.docx"
    signed = headers(target, data)
    if change == "unsigned":
        signed = {}
    elif change == "body":
        data += b"tampered"
    elif change == "filename":
        target += "x"
    else:
        signed["X-WeCom-Platform"] = "wecom"
    assert client.post(target, content=data, headers=signed).status_code == 401


@pytest.mark.parametrize("name,data", [
    ("old.doc", b"legacy binary"), ("fake.docx", b"not a zip"),
    ("fake.xlsx", b"not a zip"), ("fake.xls", b"not a legacy Excel file"),
    ("../outside.docx", b"not a path"), ("https://example.test/a.pdf", b"%PDF-"),
])
def test_invalid_documents_and_path_or_url_names_are_rejected(document_client, name, data):
    client, _ = document_client
    target = PATH + "?" + urlencode({"filename": name})
    assert client.post(target, content=data, headers=headers(target, data)).status_code == 422


def test_other_signed_platform_cannot_use_file_endpoint(document_client):
    client, _ = document_client
    data = docx_bytes()
    target = PATH + "?filename=notice.docx"
    assert client.post(target, content=data, headers=headers(target, data, platform="wecom")).status_code == 403


def test_empty_and_declared_oversized_body_are_rejected(document_client):
    client, _ = document_client
    target = PATH + "?filename=notice.docx"
    assert client.post(target, content=b"", headers=headers(target, b"")).status_code == 413
    signed = headers(target, b"")
    signed["Content-Length"] = str(50 * 1024 * 1024 + 1)
    assert client.post(target, content=b"", headers=signed).status_code == 413


def test_unknown_length_stream_cannot_exceed_file_limit(document_client):
    _, app = document_client
    target = PATH + "?filename=notice.docx"

    async def scenario():
        async def chunks():
            for _ in range(51):
                yield bytes(1024 * 1024)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            result = await client.post(target, content=chunks(), headers=headers(target, b""))
            assert result.status_code == 413

    asyncio.run(scenario())


def test_plugin_client_signs_unicode_filename_and_exact_document_bytes(document_client, monkeypatch):
    _, app = document_client
    source = Path(__file__).resolve().parents[2] / "integrations/astrbot_plugin_moyin/client.py"
    spec = importlib.util.spec_from_file_location("document_roundtrip_client", source)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    async def scenario():
        client = module.MoyinClient({
            "moyin_base_url": "http://test", "bot_api_key": KEY,
            "channel_id": "test-channel", "adapter_id": "wecom-instance", "platform": "wecom_ai_bot",
        })
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        try:
            result = await client.parse_document(
                module.SenderContext("unbound-publisher", "test-channel"), "通知 + 附件.docx", docx_bytes(),
            )
            assert result["fileName"] == "通知 + 附件.docx"
            assert "DEMO-4821" in result["blocks"][0]["text"]
        finally:
            await client.close()

    asyncio.run(scenario())
