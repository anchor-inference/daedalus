import { describe, expect, it } from "vitest";
import { setLang } from "./i18n";
import { amount, billingsInUse, buildPolicy, fieldSection, formOf, freshForm, generatePassword, lockAll, measurable, revalue, summarize, toggleAllowed, toggleIn, unpricedUncounted, withOwn, type LiveOptions, type RolePreset } from "./livepolicy";
import { allowedEfforts, roleLocked, type VisitLimits } from "./visit";

const preset = (id: string, provider: string, billing: "subscription" | "metered", efforts: string[] = [], accounts: string[] = []): RolePreset => ({
  id, label: id, provider, provider_name: provider.toUpperCase(), model: id, billing, efforts, accounts: accounts.map((a) => ({ id: a, name: a })),
});
const PRESETS = [preset("opus", "claude", "subscription", ["low", "medium", "high", "xhigh"], ["work", "home"]), preset("sonnet", "claude", "subscription"), preset("flash", "gemini", "metered")];
const OPTIONS: LiveOptions = {
  roles: [
    { id: "main", label: "Conversation", pickable: true, chooser: "visitor", current: { preset: "opus", effort: "high", account: "" }, presets: PRESETS },
    { id: "vision", label: "Vision", pickable: true, chooser: "visitor", current: { preset: "flash", effort: "", account: "" }, presets: PRESETS },
    { id: "title", label: "Titles", pickable: false, chooser: "none", current: { preset: "sonnet", effort: "", account: "" }, presets: PRESETS },
  ],
  place: "container",
  terminals: ["all", "container", "none"],
  withheld: [{ id: "memory", label: "Memory", why: "" }],
};

describe("a live link's policy", () => {
  it("starts with every role locked to its current value and no terminals", () => {
    expect(buildPolicy(freshForm(OPTIONS), OPTIONS)).toEqual({
      roles: {
        main: { preset: "opus", effort: "high", account: "", allowed: [] },
        vision: { preset: "flash", effort: "", account: "", allowed: [] },
        title: { preset: "sonnet", effort: "", account: "", allowed: [] },
      },
      budget_usd: null, budget_weekly_pct: null, terminals: "none", shell: "all", allow_unpriced: false,
    });
  });

  it("starts a host session's link with no commands for the agent, and a container's with them", () => {
    const host: LiveOptions = { ...OPTIONS, place: "host", terminals: ["all", "none"], shell: ["all", "none"] };
    expect(buildPolicy(freshForm(host), host).shell).toBe("none");
    const container: LiveOptions = { ...OPTIONS, shell: ["all", "container", "none"] };
    expect(buildPolicy(freshForm(container), container).shell).toBe("all");
    // A link saved before these fields existed reads back as it meant then: every command, unpriced allowed.
    const old = formOf({ roles: {}, terminals: "none" }, host);
    expect([old.shell, old.allowUnpriced]).toEqual(["all", true]);
    expect(fieldSection("policy.shell")).toBe("terminals");
  });

  it("says beside each limit whether the chosen models can be counted", () => {
    const priced = (id: string, measured: RolePreset["measured"], billing: "subscription" | "metered") => ({ ...preset(id, id, billing), measured });
    const presets = [priced("plan", "estimate", "subscription"), priced("paid", "price", "metered"), priced("free-ish", "unpriced", "metered")];
    const options: LiveOptions = { ...OPTIONS, roles: [{ id: "main", label: "Conversation", pickable: true, chooser: "visitor", current: { preset: "paid", effort: "", account: "" }, presets }] };
    const form = freshForm(options);
    expect(measurable(form, options)).toEqual({ usd: "all", pct: "none", unpriced: [] });
    form.roles.main = { ...form.roles.main, mode: "set", allowed: [{ preset: "plan", accounts: [], efforts: [] }, { preset: "free-ish", accounts: [], efforts: [] }] };
    expect(measurable(form, options)).toEqual({ usd: "unpriced", pct: "estimate", unpriced: ["free-ish"] });
  });

  it("carries a set only for a role the visitor can pick, and only while the set is chosen", () => {
    const form = freshForm(OPTIONS);
    form.roles.main = { ...form.roles.main, mode: "set", allowed: [{ preset: "flash", accounts: [], efforts: [] }] };
    form.roles.title = { ...form.roles.title, mode: "set", allowed: [{ preset: "flash", accounts: [], efforts: [] }] };
    form.roles.vision = { ...form.roles.vision, mode: "locked", allowed: [{ preset: "opus", accounts: [], efforts: [] }] };
    const policy = buildPolicy(form, OPTIONS);
    expect(policy.roles?.main.allowed).toEqual([{ preset: "flash", accounts: [], efforts: [] }]);
    expect(policy.roles?.title.allowed).toEqual([]);
    expect(policy.roles?.vision.allowed).toEqual([]);
  });

  it("lets the value's own preset carry several efforts, and keeps the value's effort among them", () => {
    setLang("en");
    const form = freshForm(OPTIONS);
    form.roles.main = withOwn({ ...form.roles.main, mode: "set" });
    // Entering a set puts the value's preset in it at the value's own effort: still the same as "only this".
    expect(form.roles.main.allowed).toEqual([{ preset: "opus", accounts: [], efforts: ["high"] }]);
    expect(buildPolicy(form, OPTIONS).roles?.main.allowed).toEqual([]);
    // The operator adds Low and Medium; pressing the value's own effort off is not possible, and a list that
    // dropped it gets it back.
    form.roles.main = withOwn({ ...form.roles.main, allowed: [{ preset: "opus", accounts: [], efforts: ["low", "medium"] }] });
    const policy = buildPolicy(form, OPTIONS);
    expect(policy.roles?.main).toEqual({ preset: "opus", effort: "high", account: "", allowed: [{ preset: "opus", accounts: [], efforts: ["high", "low", "medium"] }] });
    const said = summarize(form, OPTIONS, true);
    expect(said).toContain("Chats with opus only, at the effort or account the visitor picks from the set.");
    expect(said).not.toContain("Chats with opus only.");
    // Read back from the host, it is the same set and not "only this".
    const again = formOf(policy, OPTIONS);
    expect(again.roles.main.mode).toBe("set");
    expect(again.roles.main.allowed).toHaveLength(1);
    expect(buildPolicy(again, OPTIONS)).toEqual(policy);
  });

  it("reads the links made before the value could be in its set with their old meaning", () => {
    const locked = formOf({ roles: { main: { preset: "opus", effort: "high", account: "", allowed: [] } } }, OPTIONS);
    expect(locked.roles.main.mode).toBe("locked");
    const older = { roles: { main: { preset: "opus", effort: "high", account: "", allowed: [{ preset: "flash", accounts: [], efforts: [] }] } } };
    const opened = formOf(older, OPTIONS);
    expect(opened.roles.main.allowed.map((entry) => entry.preset)).toEqual(["opus", "flash"]);
    expect(buildPolicy(opened, OPTIONS).roles?.main.allowed).toEqual(older.roles.main.allowed);
    expect(formOf({}, OPTIONS).roles.main.mode).toBe("locked");
  });

  it("moves the value without leaving its old effort allowed", () => {
    const role = OPTIONS.roles[0];
    const start = withOwn({ preset: "opus", effort: "high", account: "", mode: "set", allowed: [{ preset: "flash", accounts: [], efforts: [] }] });
    const moved = revalue(start, { preset: "opus", effort: "low", account: "" }, role);
    expect(moved.allowed).toEqual([{ preset: "opus", accounts: [], efforts: ["low"] }, { preset: "flash", accounts: [], efforts: [] }]);
    const elsewhere = revalue(moved, { preset: "sonnet", effort: "", account: "" }, role);
    expect(elsewhere.allowed.map((entry) => entry.preset)).toEqual(["sonnet", "flash"]);
    // A value's preset the operator had widened stays in the set when the value moves away from it.
    const tuned = withOwn({ ...start, allowed: [{ preset: "opus", accounts: [], efforts: ["low", "high"] }] });
    expect(revalue(tuned, { preset: "sonnet", effort: "", account: "" }, role).allowed.map((entry) => entry.preset)).toEqual(["sonnet", "opus"]);
  });

  it("opens a role the agent chooses in with the session's present set and says the agent picks", () => {
    setLang("en");
    const options: LiveOptions = { ...OPTIONS, roles: [...OPTIONS.roles, {
      id: "subagents", label: "Subagents", pickable: false, chooser: "agent", presets: PRESETS,
      current: { preset: "sonnet", effort: "", account: "", allowed: [{ preset: "sonnet", accounts: [], efforts: [] }, { preset: "flash", accounts: [], efforts: [] }] },
    }] };
    const form = freshForm(options);
    expect(form.roles.main.mode).toBe("locked");
    expect(form.roles.subagents.mode).toBe("set");
    const policy = buildPolicy(form, options);
    // The value's preset takes no effort and has one account, so its entry adds nothing and is left out.
    expect(policy.roles?.subagents).toEqual({ preset: "sonnet", effort: "", account: "", allowed: [{ preset: "flash", accounts: [], efforts: [] }] });
    expect(summarize(form, options, true)).toContain("Subagents: the agent picks among 2 models.");
    expect(summarize(form, options, true)).toContain("Every other part is fixed.");
    expect([...billingsInUse(form, options)].sort()).toEqual(["metered", "subscription"]);
    expect(buildPolicy(lockAll(form, options), options).roles?.subagents.allowed).toEqual([]);
  });

  it("gives each model of a role the agent chooses in one account, and reads a link saved with several as its first", () => {
    const helpers = {
      id: "subagents", label: "Subagents", pickable: false, chooser: "agent" as const, presets: PRESETS,
      current: { preset: "flash", effort: "", account: "", allowed: [] },
    };
    const options: LiveOptions = { ...OPTIONS, roles: [...OPTIONS.roles, helpers] };
    // Saved before the window offered one account: both ticked, of which helpers only ever used the first.
    const saved = { roles: {
      subagents: { preset: "flash", effort: "", account: "", allowed: [{ preset: "opus", accounts: ["work", "home"], efforts: [] }] },
      main: { preset: "opus", effort: "high", account: "work", allowed: [{ preset: "opus", accounts: ["work", "home"], efforts: ["high"] }] },
    } };
    const form = formOf(saved, options);
    expect(form.roles.subagents.allowed.find((entry) => entry.preset === "opus")?.accounts).toEqual(["work"]);
    const policy = buildPolicy(form, options);
    expect(policy.roles?.subagents.allowed).toEqual([{ preset: "opus", accounts: ["work"], efforts: [] }]);
    // The conversation keeps several: there the visitor does choose.
    expect(policy.roles?.main.allowed).toEqual([{ preset: "opus", accounts: ["work", "home"], efforts: ["high"] }]);
    // The value's own preset in an agent's role runs on the value's account, whatever its entry listed.
    const own = { roles: { subagents: { preset: "opus", effort: "high", account: "home", allowed: [{ preset: "opus", accounts: ["work", "home"], efforts: ["high", "low"] }] } } };
    expect(buildPolicy(formOf(own, options), options).roles?.subagents.allowed).toEqual([{ preset: "opus", accounts: ["home"], efforts: ["high", "low"] }]);
  });

  it("reads typed limits with a comma and refuses what is not a positive number", () => {
    expect(amount("")).toBeNull();
    expect(amount("7,5")).toBe(7.5);
    expect(amount("-1")).toBeNaN();
    expect(amount("abc")).toBeNaN();
    const form = { ...freshForm(OPTIONS), budgetUsd: "2,5", budgetPct: "oops" };
    expect(buildPolicy(form, OPTIONS)).toMatchObject({ budget_usd: 2.5, budget_weekly_pct: null });
  });

  it("opens an existing link's policy as the form it was saved from", () => {
    const form = formOf({ roles: { main: { preset: "sonnet", effort: "", account: "", allowed: [{ preset: "opus", accounts: ["work"], efforts: ["low"] }] } }, budget_usd: 3, terminals: "container" }, OPTIONS);
    expect(form.roles.main.mode).toBe("set");
    expect(form.roles.vision.mode).toBe("locked");
    expect(form.budgetUsd).toBe("3");
    expect(form.terminals).toBe("container");
    expect(buildPolicy(lockAll(form, OPTIONS), OPTIONS).roles?.main).toEqual({ preset: "opus", effort: "high", account: "", allowed: [] });
  });

  it("knows which way of paying the reachable models use", () => {
    const form = freshForm(OPTIONS);
    expect([...billingsInUse(form, OPTIONS)].sort()).toEqual(["metered", "subscription"]);
    form.roles.vision = { ...form.roles.vision, preset: "sonnet" };
    expect([...billingsInUse(form, OPTIONS)]).toEqual(["subscription"]);
  });

  it("toggles presets, efforts and accounts without duplicates", () => {
    const once = toggleAllowed([], "opus", true);
    expect(toggleAllowed(once, "opus", true)).toBe(once);
    expect(toggleAllowed(once, "opus", false)).toEqual([]);
    expect(toggleIn(["low"], "low", true)).toEqual(["low"]);
    expect(toggleIn(["low", "high"], "low", false)).toEqual(["high"]);
  });

  it("says in a sentence what the holder can do", () => {
    setLang("en");
    const form = { ...freshForm(OPTIONS), budgetUsd: "5", budgetPct: "3" };
    form.roles.main = { ...form.roles.main, mode: "set", allowed: [{ preset: "flash", accounts: [], efforts: [] }] };
    const said = summarize(form, OPTIONS, true);
    expect(said).toContain("Opens with a password.");
    expect(said).toContain("Chats with opus or 1 more model.");
    expect(said).toContain("$5.00");
    expect(said).toContain("3% of the week");
    expect(said).toContain("No terminals.");
    expect(said).toContain("loses 1 reach");
    expect(summarize(freshForm(OPTIONS), OPTIONS, false)).toContain("no password");
    // The count agrees with its noun in Russian too: "ещё 1 моделей" was built by hand.
    setLang("ru");
    expect(summarize(form, OPTIONS, true)).toContain("или ещё с 1 моделью.");
    form.roles.main = { ...form.roles.main, allowed: [{ preset: "flash", accounts: [], efforts: [] }, { preset: "sonnet", accounts: [], efforts: [] }] };
    expect(summarize(form, OPTIONS, true)).toContain("или одной из ещё 2 моделей.");
    setLang("en");
  });

  it("leaves a host session's files to read and a container's to change, and marks a link that counts no unpriced model", () => {
    const host: LiveOptions = { ...OPTIONS, place: "host", terminals: ["all", "none"], shell: ["all", "none"], files: ["all", "read", "none"] };
    expect(buildPolicy(freshForm(host), host).files).toBe("read");
    const container: LiveOptions = { ...OPTIONS, files: ["all", "read", "none"] };
    expect(buildPolicy(freshForm(container), container).files).toBe("all");
    // A link from before the setting keeps every file tool, as it did.
    expect(formOf({ roles: {} }, host).files).toBe("all");
    expect(formOf({ roles: {}, files: "none" }, host).files).toBe("none");
    expect(fieldSection("policy.files")).toBe("terminals");
    expect(unpricedUncounted({ budget_usd: 3 })).toBe(true);
    expect(unpricedUncounted({ budget_usd: 3, allow_unpriced: true })).toBe(false);
    expect(unpricedUncounted({ budget_weekly_pct: 3 })).toBe(false);
    expect(unpricedUncounted(undefined)).toBe(false);
  });

  it("makes a password of four groups and names a refused field's section", () => {
    expect(generatePassword()).toMatch(/^[a-z2-9]{4}(-[a-z2-9]{4}){3}$/);
    expect(fieldSection("password")).toBe("access");
    expect(fieldSection("policy.roles.main")).toBe("models");
    expect(fieldSection("policy.budget_usd")).toBe("limits");
    expect(fieldSection("policy.terminals")).toBe("terminals");
  });
});

describe("a visitor's limits", () => {
  const limits: VisitLimits = {
    roles: {
      main: { preset: "opus", effort: "high", account: "", allowed: [{ preset: "flash", accounts: [], efforts: [] }, { preset: "sonnet", accounts: [], efforts: ["low"] }] },
      vision: { preset: "flash", effort: "", account: "", allowed: [] },
    },
    budget: { usd: null, weekly_pct: null },
    terminals: "none",
  };
  it("narrows efforts per preset and leaves an open one to any", () => {
    expect(allowedEfforts("main", "opus", limits)).toEqual(["high"]);
    expect(allowedEfforts("main", "flash", limits)).toBeNull();
    expect(allowedEfforts("main", "sonnet", limits)).toEqual(["low"]);
    expect(allowedEfforts("translation", "opus", limits)).toBeNull();
  });
  it("calls a role with no set locked", () => {
    expect(roleLocked("vision", limits)).toBe(true);
    expect(roleLocked("main", limits)).toBe(false);
    expect(roleLocked("translation", limits)).toBe(false);
  });
});
