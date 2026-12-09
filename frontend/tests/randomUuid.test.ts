import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import test from "node:test";
import { randomUuid } from "../src/utils/randomUuid.ts";

function withCrypto(source: unknown, check: () => void) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: source });
  try { check(); }
  finally {
    if (previous) Object.defineProperty(globalThis, "crypto", previous);
    else Reflect.deleteProperty(globalThis, "crypto");
  }
}

test("native UUID generation preserves its receiver and avoids an extra random draw", () => {
  const expected = "601e8f1c-50fd-4b87-8b14-176e329a7ace";
  const source = {
    randomUUID() { assert.equal(this, source); return expected; },
    getRandomValues() { assert.fail("native UUID should not draw twice"); },
  };
  withCrypto(source, () => assert.equal(randomUuid(), expected));
});

test("plain HTTP without randomUUID uses 16 secure bytes and a valid v4 UUID", () => {
  const source = {
    getRandomValues(bytes: Uint8Array) {
      assert.equal(this, source);
      assert.ok(bytes instanceof Uint8Array);
      assert.equal(bytes.byteLength, 16);
      bytes.set(Array.from({ length: 16 }, (_, i) => i));
      return bytes;
    },
  };
  withCrypto(source, () => assert.equal(randomUuid(), "00010203-0405-4607-8809-0a0b0c0d0e0f"));
});

test("fallback masks the version and variant without weakening the other bytes", () => {
  withCrypto({ getRandomValues: (bytes: Uint8Array) => bytes.fill(255) }, () => {
    assert.equal(randomUuid(), "ffffffff-ffff-4fff-bfff-ffffffffffff");
  });
});

test("zero bytes keep their padding and still have v4 and RFC variant bits", () => {
  withCrypto({ getRandomValues: (bytes: Uint8Array) => bytes.fill(0) }, () => {
    assert.equal(randomUuid(), "00000000-0000-4000-8000-000000000000");
  });
});

test("fallback produces distinct server-compatible UUIDs using the actual CSPRNG", () => {
  withCrypto({ getRandomValues: webcrypto.getRandomValues.bind(webcrypto) }, () => {
    const values = Array.from({ length: 1024 }, randomUuid);
    assert.equal(new Set(values).size, values.length);
    for (const value of values) assert.match(value, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });
});

test("missing crypto or entropy support fails explicitly without a weak random fallback", () => {
  for (const source of [undefined, {}, { randomUUID: "unsupported" }]) {
    withCrypto(source, () => assert.throws(randomUuid, /无法生成安全的请求标识/));
  }
});

test("entropy failures remain visible to the caller rather than inventing an identifier", () => {
  withCrypto({ getRandomValues() { throw new Error("entropy unavailable"); } }, () => {
    assert.throws(randomUuid, /entropy unavailable/);
  });
});
