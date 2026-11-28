// @vitest-environment jsdom
import { beforeAll, describe, expect, it } from "vitest";
import { ApiError } from "../api";
import { setLang } from "../i18n";
import { clipboardError, dropFailure, isSignedOut, landClipboard, modeOf } from "./drop";

beforeAll(() => setLang("en"));

const picture = { ok: true as const, name: "clipboard-1.png", type: "image/png", bytes: new Uint8Array([1, 2, 3]), width: 3, height: 1 };

describe("which mode the Quick window shows", () => {
  it("is the drop only when the shortcut said so", () => {
    expect(modeOf("drop")).toBe("drop");
    expect(modeOf("chat")).toBe("chat");
    // A shell older than Quick Drop says nothing, and a stranger's value is not a reason to show nothing.
    expect(modeOf(undefined)).toBe("chat");
    expect(modeOf("atlas")).toBe("chat");
  });
});

describe("what the clipboard button puts in the box", () => {
  it("lands text at the caret with the words around it kept apart", () => {
    expect(landClipboard({ ok: true, text: "milk", picture: null }, "", 0)).toMatchObject({ text: "milk", caret: 4, picture: null, error: "" });
    expect(landClipboard({ ok: true, text: "milk", picture: null }, "buy", 3)).toMatchObject({ text: "buy milk", caret: 8 });
    expect(landClipboard({ ok: true, text: "milk", picture: null }, "buy eggs", 3)).toMatchObject({ text: "buy milk eggs", caret: 8 });
    expect(landClipboard({ ok: true, text: "milk", picture: null }, "buy ", 4)).toMatchObject({ text: "buy milk", caret: 8 });
  });

  it("trims what a copied line drags along and turns Windows line ends into one", () => {
    expect(landClipboard({ ok: true, text: "one\r\ntwo\r\n", picture: null }, "", 0).text).toBe("one\ntwo");
    expect(landClipboard({ ok: true, text: "   \n", picture: null }, "kept", 4)).toMatchObject({ text: "kept", caret: 4 });
  });

  it("clamps a caret that is not in the text and keeps a picture beside the text", () => {
    const landed = landClipboard({ ok: true, text: "caption", picture }, "ab", 99);
    expect(landed.text).toBe("ab caption");
    expect(landed.picture).toBe(picture);
    expect(landed.error).toBe("");
  });

  it("says why there is nothing, and why a picture was refused without losing the text", () => {
    expect(landClipboard({ ok: false, error: "empty", detail: "" }, "x", 1)).toMatchObject({ text: "x", error: "The clipboard is empty." });
    expect(landClipboard({ ok: false, error: "failed", detail: "locked" }, "", 0).error).toBe("The clipboard could not be read: locked");
    const refused = landClipboard({ ok: true, text: "kept", picture: { ok: false, error: "large", detail: "" } }, "", 0);
    expect(refused.text).toBe("kept");
    expect(refused.picture).toBeNull();
    expect(refused.error).toBe("The picture on the clipboard is too large to send.");
    expect(landClipboard(null, "x", 1)).toMatchObject({ text: "x", picture: null, error: "" });
    expect(clipboardError("whatever")).toBe("The clipboard could not be read.");
  });
});

describe("what a drop that did not go says", () => {
  it("names a host that did not answer, in words, and says the draft is kept", () => {
    expect(dropFailure(new TypeError("Failed to fetch"))).toBe("Daedalus is not answering. Nothing was dropped; what you wrote is still here.");
  });

  it("gives the host's own reason, as one sentence, then the same reassurance", () => {
    expect(dropFailure(new ApiError(400, "A drop needs text or a file"))).toBe("A drop needs text or a file. Nothing was dropped; what you wrote is still here.");
    expect(dropFailure(new ApiError(413, "too big"))).toContain("larger than the server accepts");
  });

  it("says to sign in when the host refused the session, and not that the draft is kept", () => {
    expect(isSignedOut(new ApiError(401, "no"))).toBe(true);
    expect(isSignedOut(new ApiError(403, "no"))).toBe(true);
    expect(isSignedOut(new ApiError(500, "no"))).toBe(false);
    expect(isSignedOut(new TypeError("Failed to fetch"))).toBe(false);
    expect(dropFailure(new ApiError(401, "no"))).toBe("Sign in to Daedalus in its main window first.");
  });
});
