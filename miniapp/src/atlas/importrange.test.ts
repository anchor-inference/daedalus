import { describe, expect, it } from "vitest";
import { countWords, importProgress, rangeWords, sinceOf } from "./telegram";

const t = (key: string, vars?: Record<string, string | number>) => `${key}:${JSON.stringify(vars ?? {})}`;

describe("an import's count and range", () => {
  it("says 'N of the range' while the range is counted, and 'N so far' with an indeterminate bar when it is not", () => {
    const job = { status: "running" as const, processed_count: 12, total_estimated: 14, total_known: true, flood_wait_seconds: 0, flood_wait_until: null };
    expect(countWords(job, t)).toBe('atlas.tg.processed:{"n":12,"total":14}');
    expect(importProgress(job, 0).fraction).toBeCloseTo(12 / 14);
    const unknown = { ...job, total_estimated: 0, total_known: false };
    expect(countWords(unknown, t)).toBe('atlas.tg.soFar:{"n":12}');
    expect(importProgress(unknown, 0).fraction).toBeNull();
    expect(countWords({ ...unknown, status: "done" as const }, t)).toBe('atlas.tg.processed:{"n":12,"total":12}');
  });

  it("turns a quick choice into the day the date field holds", () => {
    const today = new Date(2026, 10, 29, 15, 0);
    expect(sinceOf("3d", today)).toBe("2026-11-27");
    expect(sinceOf("week", today)).toBe("2026-11-23");
    expect(sinceOf("month", today)).toBe("2026-10-31");
    expect(sinceOf("all", today)).toBe("");
  });

  it("names a finished import's dates", () => {
    expect(rangeWords("2026-11-27T10:00:00+00:00", "2026-11-29T11:00:00+00:00", "en-GB")).toMatch(/27 Nov 2026 – 29 Nov 2026/);
  });
});
