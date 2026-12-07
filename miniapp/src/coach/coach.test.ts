import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../i18n";
import { seedMessage } from "./coach";

afterEach(() => setLang("en"));

describe("the coach's first turn", () => {
  it("frames the draft in the reader's language, so the coach answers in it", () => {
    setLang("en");
    expect(seedMessage("  fix the menu page \n")).toBe("Help me improve this prompt:\n\nfix the menu page");
    setLang("ru");
    expect(seedMessage("почини меню")).toBe("Помоги улучшить этот промпт:\n\nпочини меню");
  });

  it("asks for help writing one when there is no draft", () => {
    setLang("en");
    expect(seedMessage("   ")).toBe("Help me write a prompt.");
    setLang("ru");
    expect(seedMessage("")).toBe("Помоги мне написать промпт.");
  });

  it("keeps a draft's own braces and bars as they were typed", () => {
    expect(seedMessage("use {name} | {n}")).toContain("use {name} | {n}");
  });
});
