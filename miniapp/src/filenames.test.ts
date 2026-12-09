// No two modules may differ only in the case of their names. An import names a module without its
// extension ("./IssueImport"), and on Windows and on a Mac the file system does not tell
// IssueImport.tsx from issueimport.ts: the board's sheet and its model once sat side by side under
// those two names, Linux built them, and the Windows app's own build of main failed with TS1261 and
// TS2305, so the Beta channel's update was rolled back there.
import { describe, expect, it } from "vitest";

const MODULES = Object.keys(import.meta.glob("./**/*.{ts,tsx,js,jsx}"));

describe("module file names", () => {
  it("never differ only in case", () => {
    const seen = new Map<string, string>();
    const clashes: string[] = [];
    for (const file of MODULES) {
      const key = file.replace(/\.(tsx?|jsx?)$/, "").toLowerCase();
      const earlier = seen.get(key);
      if (earlier !== undefined && earlier !== file) clashes.push(`${earlier} ~ ${file}`);
      seen.set(key, file);
    }
    expect(MODULES.length).toBeGreaterThan(100);
    expect(clashes).toEqual([]);
  });
});
