import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "./i18n";
import { EFFORT_LEVELS, mappedNote, sentAs, sentHint } from "./effortlevels";
import { REASONING_EFFORTS } from "./models";

// Plans as the host writes them (daedalus/providers/effort.py): level → sent.
const OPUS_55 = { off: "low", low: "low", medium: "medium", high: "high", xhigh: "xhigh", max: "max" };
const DEEPSEEK = { off: "off", low: "low", medium: "high", high: "high", xhigh: "max", max: "max" };
const VLLM = { off: "off", low: "on", medium: "on", high: "on", xhigh: "on", max: "on" };

describe("the six levels", () => {
  afterEach(() => setLang("en"));

  it("are off and the five efforts, the same five every chooser offers", () => {
    expect([...EFFORT_LEVELS]).toEqual(["off", ...REASONING_EFFORTS]);
    expect([...EFFORT_LEVELS]).toEqual(["off", "low", "medium", "high", "xhigh", "max"]);
  });

  it("say nothing about a level that goes out as chosen, or a model the host does not know", () => {
    expect(sentAs(OPUS_55, "max")).toBeNull();
    expect(mappedNote(OPUS_55, "high")).toBe("");
    expect(sentAs({}, "max")).toBeNull();
    expect(sentAs(undefined, "xhigh")).toBeNull();
    expect(sentHint(undefined, "low")).toBeUndefined();
  });

  it("name the level a model that lacks the chosen one really gets", () => {
    setLang("en");
    expect(sentAs(DEEPSEEK, "medium")).toBe("high");
    expect(mappedNote(DEEPSEEK, "medium")).toBe("This model has no Medium: it is sent as High.");
    expect(mappedNote(DEEPSEEK, "xhigh")).toBe("This model has no Extra high: it is sent as Max.");
    expect(sentHint(DEEPSEEK, "xhigh")).toBe("sent as Max");
    setLang("ru");
    expect(mappedNote(DEEPSEEK, "medium")).toBe("У этой модели нет уровня «Среднее»: отправляется как «Высокое».");
  });

  it("say off is the lowest level on a model that cannot stop thinking, under either name for off", () => {
    setLang("en");
    expect(mappedNote(OPUS_55, "off")).toBe("This model cannot stop thinking: Off is sent as Low.");
    expect(sentAs(OPUS_55, "none")).toBe("low");
    setLang("ru");
    expect(mappedNote(OPUS_55, "off")).toBe("Эта модель не может не рассуждать: «Выкл» отправляется как «Низкое».");
  });

  it("say a level only turns thinking on where the server takes none", () => {
    setLang("en");
    expect(sentAs(VLLM, "off")).toBeNull();
    expect(mappedNote(VLLM, "max")).toBe("This model takes no level: Max only turns thinking on.");
  });
});
