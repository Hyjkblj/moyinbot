import { applyPreviewHeaders, workflowApi } from "./api";

import { saveDownload } from "./download";

export async function saveStudentFile(kind: "file" | "template" | "reference" | "feedback", id: string, filename: string, assetId?: string): Promise<boolean> {
  const headers = new Headers();
  applyPreviewHeaders(headers);
  return saveDownloadFile(`/api/workflow-runtime/downloads/${kind}/${encodeURIComponent(id)}${assetId ? `?asset_id=${encodeURIComponent(assetId)}` : ""}`, filename, headers);
}

export async function saveDownloadFile(endpoint: string, filename: string, headers?: Headers): Promise<boolean> {
  const response = await fetch(endpoint, { credentials: "include", headers });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "文件下载失败，请重试");
  }
  const dialogs = document.querySelectorAll<HTMLDialogElement>("dialog[open]");
  const container = dialogs.length ? dialogs[dialogs.length - 1] : document.body;
  saveDownload(await response.blob(), filename || "下载文件", container);
  return true;
}

export async function saveExcelMemoryFile(nodeId: string, kind: "original" | "copy", filename: string) {
  const endpoint = `/api/workflow-runtime/node-instances/${encodeURIComponent(nodeId)}/excel-memory/${kind}/file`;
  const response = await fetch(endpoint, { credentials: "include", cache: "no-store" });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "文件下载失败，请重试");
  }
  const token = response.headers.get("X-Excel-Download-Receipt");
  if (!token) throw new Error("文件下载回执缺失，请重新下载");
  const body = await response.blob();
  const dialogs = document.querySelectorAll<HTMLDialogElement>("dialog[open]");
  saveDownload(body, filename, dialogs.length ? dialogs[dialogs.length - 1] : document.body);
  return workflowApi.acknowledgeExcelDownload(nodeId, kind, token);
}
