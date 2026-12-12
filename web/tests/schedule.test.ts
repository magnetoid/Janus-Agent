import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { editableSchedule } from "../src/lib/schedule.ts";

describe("editableSchedule", () => {
  it("gives a one-off job's time, not the sentence that describes it", () => {
    const schedule = {
      kind: "once",
      run_at: "2026-12-31T09:00:00+01:00",
      display: "once at 2026-12-31 09:00",
    };
    assert.equal(editableSchedule(schedule), "2026-12-31T09:00:00+01:00");
  });

  it("gives a cron job's expression and an interval as it was typed", () => {
    assert.equal(editableSchedule({ kind: "cron", expr: "0 9 * * *" }), "0 9 * * *");
    assert.equal(editableSchedule({ kind: "interval", minutes: 30, display: "every 30m" }), "every 30m");
  });

  it("is empty for a job with no schedule", () => {
    assert.equal(editableSchedule(undefined), "");
  });
});
