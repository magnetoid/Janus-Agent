import assert from "node:assert/strict";
import { test } from "node:test";

import { cronOutcomeLabel, cronOutcomeTone } from "../src/lib/cronOutcome.ts";

test("labels match the CLI", () => {
  assert.equal(cronOutcomeLabel("completed"), "🟢 COMPLETED");
  assert.equal(cronOutcomeLabel("failed"), "🔴 FAILED");
  assert.equal(cronOutcomeLabel("unverified"), "unverified");
  assert.equal(cronOutcomeLabel(null), "");
  assert.equal(cronOutcomeLabel("bogus"), "");
});

test("failed is destructive, completed is success", () => {
  assert.equal(cronOutcomeTone("failed"), "destructive");
  assert.equal(cronOutcomeTone("completed"), "success");
  assert.equal(cronOutcomeTone("retrying"), "warning");
  assert.equal(cronOutcomeTone("unverified"), "secondary");
});
