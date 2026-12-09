import test from "node:test";
import assert from "node:assert/strict";
import { getSidebarTabIndex, resolveSidebarItemState } from "../src/features/home/workspaceSidebarLogic.ts";

test("teacher navigation exposes only the active item as current", () => {
  assert.deepEqual(resolveSidebarItemState("templates", "templates"), {
    active: true,
    ariaCurrent: "page",
  });
  assert.deepEqual(resolveSidebarItemState("templates", "cloud"), {
    active: false,
    ariaCurrent: undefined,
  });
});

test("student navigation keeps one roving tab stop", () => {
  assert.equal(getSidebarTabIndex("learning", "learning"), 0);
  assert.equal(getSidebarTabIndex("learning", "flows"), -1);
});
