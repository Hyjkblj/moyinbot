import assert from "node:assert/strict";
import test from "node:test";
import { authApi, AuthApiError } from "../src/features/auth/authApi.ts";

test("session lookup uses only the requested role and carries cancellation", async (context) => {
  const original = globalThis.fetch;
  context.after(() => { globalThis.fetch = original; });
  const abort = new AbortController();
  const calls: { path: string; init?: RequestInit }[] = [];
  globalThis.fetch = async (path, init) => {
    calls.push({ path: String(path), init });
    return new Response(JSON.stringify({ id: 1, name: "合成账号" }), { status: 200 });
  };
  await authApi.me("student", abort.signal);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, "/api/auth/student/me");
  assert.equal(calls[0].init?.credentials, "include");
  assert.equal(calls[0].init?.signal, abort.signal);
});

test("expired student session stays unauthorized without trying teacher cookies", async (context) => {
  const original = globalThis.fetch;
  context.after(() => { globalThis.fetch = original; });
  const calls: string[] = [];
  globalThis.fetch = async (path) => {
    calls.push(String(path));
    return new Response(JSON.stringify({ detail: "登录已失效" }), { status: 401 });
  };
  await assert.rejects(authApi.me("student"), (error: unknown) => error instanceof AuthApiError && error.status === 401);
  assert.deepEqual(calls, ["/api/auth/student/me"]);
});
