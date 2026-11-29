// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { attachmentSource } from "./attachments";
import { tabsFor } from "./panel";
import { ownerOnly, routed, setVisitLimits, shareToken, visitFiles } from "./visit";

const TOKEN = "A".repeat(43);

describe("a live link's page", () => {
  it("knows its token only from a /v/ address with a long one", () => {
    expect(shareToken(`/v/${TOKEN}/`)).toBe(TOKEN);
    expect(shareToken(`/v/${TOKEN}`)).toBe(TOKEN);
    expect(shareToken("/v/short/")).toBeNull();
    expect(shareToken("/app/agents/x")).toBeNull();
    expect(shareToken(`/app/v/${TOKEN}/`)).toBeNull();
  });

  it("puts the API and the sockets under the link, and nothing else", () => {
    expect(routed("/api/sessions/s1/stream", TOKEN)).toBe(`/v/${TOKEN}/api/sessions/s1/stream`);
    expect(routed("/ws/terminals/t1?ticket=x", TOKEN)).toBe(`/v/${TOKEN}/ws/terminals/t1?ticket=x`);
    expect(routed(`ws://${window.location.host}/ws/browsers/g`, TOKEN)).toBe(`ws://${window.location.host}/v/${TOKEN}/ws/browsers/g`);
    expect(routed("https://elsewhere.example/api/x", TOKEN)).toBe("https://elsewhere.example/api/x");
    expect(routed("/v/assets/index.js", TOKEN)).toBe("/v/assets/index.js");
    expect(routed("/api/sessions/s1", null)).toBe("/api/sessions/s1");
  });

  it("leaves the operator's own reads out of the page, so the door has nothing to refuse", () => {
    expect(ownerOnly("/api/computer")).toBe("/api/computer");
    window.history.pushState({}, "", `/v/${TOKEN}/`);
    try {
      expect(ownerOnly("/api/computer")).toBeNull();
    } finally {
      window.history.pushState({}, "", "/");
    }
  });

  it("opens a kept file through the conversation on a link's page, and by its handle in the operator's app", () => {
    const kept = { name: "spec.pdf", mime: "application/pdf", kept: "0123456789ab" };
    expect(attachmentSource("s1", kept).base).toBe("/api/files/0123456789ab");
    window.history.pushState({}, "", `/v/${TOKEN}/`);
    try {
      // The handle's own route names no conversation and the door refuses it.
      expect(attachmentSource("s1", kept)).toEqual({ base: "/api/sessions/s1/kept/0123456789ab", path: "spec.pdf", mime: "application/pdf" });
    } finally {
      window.history.pushState({}, "", "/");
    }
  });

  it("draws no Files tab where the link leaves the visitor none of the conversation's files", () => {
    const limits = (files: "all" | "read" | "none") => ({ roles: {}, budget: { usd: null, weekly_pct: null }, terminals: "none" as const, files });
    window.history.pushState({}, "", `/v/${TOKEN}/`);
    try {
      setVisitLimits(limits("read"));
      expect(visitFiles()).toBe("read");
      expect(tabsFor("session")).toContain("files");
      setVisitLimits(limits("none"));
      expect(tabsFor("session")).not.toContain("files");
      expect(tabsFor("session")).not.toContain("preview");
    } finally {
      setVisitLimits(null);
      window.history.pushState({}, "", "/");
    }
    // The operator's app is never narrowed by it.
    expect(visitFiles()).toBe("all");
    expect(tabsFor("session")).toContain("files");
  });
});
