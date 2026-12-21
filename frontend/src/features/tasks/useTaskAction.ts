import { useRef, useState } from "react";
import { randomUuid } from "../../utils/randomUuid";
import { TaskApiError, taskApi, waitForFileOperation } from "./taskApi";
import type { FileOperation } from "./taskApi";

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "请求失败，请稍后重试";
}

export function useTaskAction() {
  const pending = useRef(false);
  const lastRequest = useRef<{ signature: string; key: string } | null>(null);
  const fileRequest = useRef<{ signature: string; key: string; file?: File } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(action: () => Promise<void>) {
    if (pending.current) return false;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
      return true;
    } catch (failure) {
      setError(errorMessage(failure));
      return false;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function write<T>(method: string, path: string, input?: object): Promise<T> {
    const body = input === undefined ? undefined : JSON.stringify(input);
    const signature = JSON.stringify([method, path, body]);
    if (lastRequest.current?.signature !== signature) {
      lastRequest.current = { signature, key: randomUuid() };
    }
    const result = await taskApi.write<T>(method, path, body, lastRequest.current.key);
    lastRequest.current = null;
    return result;
  }

  async function writeFile(method: string, path: string, input: object, options?: { file?: File; wait?: boolean }) {
    const signature = JSON.stringify([method, path, input]);
    if (fileRequest.current?.signature !== signature || fileRequest.current.file !== options?.file) {
      fileRequest.current = { signature, key: randomUuid(), file: options?.file };
    }
    let body: string | FormData = JSON.stringify(input);
    if (options?.file) {
      body = new FormData();
      body.set("file", options.file);
      for (const [name, value] of Object.entries(input)) body.set(name, String(value));
    }
    try {
      const operation = await taskApi.write<FileOperation>(method, path, body, fileRequest.current.key);
      if (options?.wait !== false || operation.status === "failed") await waitForFileOperation(operation);
    } catch (failure) {
      if (failure instanceof TaskApiError && failure.status === 409) fileRequest.current = null;
      throw failure;
    }
    fileRequest.current = null;
  }

  return { busy, error, run, write, writeFile };
}
