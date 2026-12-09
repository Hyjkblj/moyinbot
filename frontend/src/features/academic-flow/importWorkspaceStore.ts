import type { ImportWorkspace } from "./flowImportsApi";

const DB_NAME = "moyin-document-workspaces";
const STORE = "drafts";
const MAX_LOCAL_DRAFTS = 5;
let pending: Promise<unknown> = Promise.resolve();

function ordered<T>(action: () => Promise<T>): Promise<T> {
  const next = pending.then(action);
  pending = next.catch(() => {});
  return next;
}

function openStore(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "id" });
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(new Error("无法打开本机草稿存储"));
    request.onblocked = () => reject(new Error("请关闭其他导入窗口后重试"));
  });
}

async function transaction<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const database = await openStore();
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = database.transaction(STORE, mode);
      const request = run(tx.objectStore(STORE));
      tx.oncomplete = () => resolve(request.result);
      tx.onerror = tx.onabort = () => reject(new Error("本机草稿保存失败，请检查浏览器存储空间"));
    });
  } finally { database.close(); }
}

export async function removeWorkspace(id: string) {
  await ordered(() => transaction("readwrite", (store) => store.delete(id)));
}

async function readWorkspaces(ownerId: number): Promise<ImportWorkspace[]> {
  const values = await transaction<ImportWorkspace[]>("readonly", (store) => store.getAll());
  const expired = values.filter((value) => value.schemaVersion !== "1.0" || Date.parse(value.expiresAt) <= Date.now() || !Number.isFinite(Date.parse(value.expiresAt)));
  await Promise.all(expired.map((value) => transaction("readwrite", (store) => store.delete(value.id))));
  return values.filter((value) => !expired.includes(value) && value.ownerId === ownerId)
    .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

export function listWorkspaces(ownerId: number): Promise<ImportWorkspace[]> {
  return ordered(() => readWorkspaces(ownerId));
}

export async function storeWorkspace(draft: ImportWorkspace) {
  await ordered(async () => {
    const current = await readWorkspaces(draft.ownerId);
    if (!current.some((value) => value.id === draft.id) && current.length >= MAX_LOCAL_DRAFTS) {
      throw new Error("本机最多保留 5 份未暂存草稿，请先暂存或放弃已有草稿");
    }
    await transaction("readwrite", (store) => store.put(draft));
  });
}
