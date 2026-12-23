import { randomUuid } from "../../utils/randomUuid";
import type { MaterialLibrary } from "../academic-flow/api";
import { taskApi, waitForFileOperation, type FileOperation } from "../tasks/taskApi";

export async function getWorkspaceLibrary(): Promise<MaterialLibrary> {
  const personalFiles: MaterialLibrary["personalFiles"] = [];
  let cursor: string | undefined;
  do {
    const page = await taskApi.drive("", cursor);
    personalFiles.push(...page.items.filter(file => file.state === "ready"));
    cursor = page.nextCursor ?? undefined;
  } while (cursor);
  return { personalFiles, flows: [] };
}

export async function uploadWorkspaceFile(file: File) {
  const body = new FormData();
  body.set("file", file);
  const result = await taskApi.write<FileOperation>("POST", "/me/drive/files", body, randomUuid());
  await waitForFileOperation(result);
}

export async function deleteWorkspaceFile(fileId: string) {
  const result = await taskApi.write<FileOperation>("DELETE", "/me/drive/files/" + encodeURIComponent(fileId), "{}", randomUuid());
  await waitForFileOperation(result);
}

export function workspaceDownloadUrl(fileId: string) {
  return taskApi.contentUrl(fileId, "drive");
}
