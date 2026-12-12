import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { helpDocId, isHelpKey } from "../src/lib/help.ts";

describe("helpDocId", () => {
  it("names the guide after the page's address", () => {
    assert.equal(helpDocId("/cron"), "user-guide/dashboard/cron");
    assert.equal(helpDocId("/env/"), "user-guide/dashboard/env");
  });

  it("falls back to the overview for a page without a guide", () => {
    for (const path of ["/", "", "/kanban", "/constructor"]) {
      assert.equal(helpDocId(path), "user-guide/dashboard/index");
    }
  });
});

describe("isHelpKey", () => {
  const press = (over: object = {}) =>
    ({ key: "?", altKey: false, ctrlKey: false, metaKey: false, target: null, ...over });
  const inside = (found: string) =>
    ({ closest: (selector: string) => (selector.includes(found) ? {} : null) }) as unknown as EventTarget;

  it("is the question mark on its own", () => {
    assert.equal(isHelpKey(press()), true);
    assert.equal(isHelpKey(press({ key: "/" })), false);
    assert.equal(isHelpKey(press({ ctrlKey: true })), false);
    assert.equal(isHelpKey(press({ metaKey: true })), false);
  });

  it("leaves the question mark to whatever is being typed into", () => {
    assert.equal(isHelpKey(press({ target: inside("textarea") })), false);
    assert.equal(isHelpKey(press({ target: inside(".xterm") })), false);
    assert.equal(isHelpKey(press({ target: { isContentEditable: true } })), false);
    assert.equal(isHelpKey(press({ target: inside("nothing of the kind") })), true);
  });
});
