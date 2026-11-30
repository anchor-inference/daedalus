// @vitest-environment jsdom
// The mode's first place is the conversation with the assistant, named Atlas: it was called Today, which named
// the day beside it rather than the thing the operator opens it for.
import { describe, expect, it } from "vitest";
import { atlasPath } from "../router";
import { VIEW_ICONS, atlasRoute } from "./AtlasShell";
import { VIEWS } from "./types";
import { t } from "../i18n";

describe("the assistant's place", () => {
  it("is the first of the six, at /app/atlas/chat, with a conversation's icon and the assistant's name", () => {
    expect(VIEWS[0]).toBe("chat");
    expect(atlasPath("chat")).toBe("/app/atlas/chat");
    expect(VIEW_ICONS.chat).toBe("chat");
    expect(t("atlas.view.chat")).toBe("Atlas");
  });

  it("is where the mode's bare address and any unknown one land, a link kept from before among them", () => {
    expect(atlasRoute({ detail: null, inner: null }).view).toBe("chat");
    expect(atlasRoute({ detail: "chat", inner: null })).toEqual({ view: "chat", tab: "", rest: null, moved: null });
    expect(atlasRoute({ detail: "today", inner: null }).view).toBe("chat");
  });
});
