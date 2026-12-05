import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { errorMessage, isoTimeAgo, isoTimeUntil } from "../src/lib/utils.ts";

describe("errorMessage", () => {
  it("reads FastAPI's detail out of a failed request", () => {
    const error = new Error('503: {"detail":"Scheduler unavailable"}');
    assert.equal(errorMessage(error), "Scheduler unavailable");
  });

  it("keeps the whole message when there is no detail to read", () => {
    for (const message of [
      "500: Internal Server Error",
      '422: {"detail":[{"loc":["body"],"msg":"field required"}]}',
      "Failed to fetch",
    ]) {
      assert.equal(errorMessage(new Error(message)), message);
    }
  });

  it("accepts values that are not errors", () => {
    assert.equal(errorMessage("timed out"), "timed out");
  });
});

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

function fromNow(ms: number): string {
  return new Date(Date.now() + ms).toISOString();
}

describe("isoTimeUntil", () => {
  it("counts down in the largest whole unit", () => {
    assert.equal(isoTimeUntil(fromNow(5 * MINUTE + 10_000)), "in 5m");
    assert.equal(isoTimeUntil(fromNow(9 * HOUR + 10 * MINUTE)), "in 9h");
    assert.equal(isoTimeUntil(fromNow(DAY + HOUR)), "tomorrow");
    assert.equal(isoTimeUntil(fromNow(4 * DAY + HOUR)), "in 4d");
  });

  it("calls a time that has come, or is under a minute away, due now", () => {
    assert.equal(isoTimeUntil(fromNow(30_000)), "due now");
    assert.equal(isoTimeUntil(fromNow(-5 * MINUTE)), "due now");
  });

  it("does not guess at a value it cannot read", () => {
    assert.equal(isoTimeUntil("not a date"), "unknown");
  });

  it("mirrors isoTimeAgo for the same distance", () => {
    for (const ms of [5 * MINUTE, 9 * HOUR, 4 * DAY]) {
      const ago = isoTimeAgo(fromNow(-ms - 10_000));
      const until = isoTimeUntil(fromNow(ms + 10_000));
      assert.equal(until, `in ${ago.replace(/ ago$/, "")}`);
    }
  });
});
