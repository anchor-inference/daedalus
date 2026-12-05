// @vitest-environment jsdom
// Atlas carries an "Alpha" mark wherever a person enters it. The label is drawn in both languages
// with its meaning in the title, the settings say the same in a line, and the places that enter the
// mode keep the mark: the browser checks (check_atlas_mode.py) look at it drawn, this looks at the
// words and at the wiring a refactor could drop without any screen failing to render.

/// <reference types="vite/client" />
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { AlphaNote, AlphaTag } from "./alphatag";
import { setLang } from "./i18n";
import sidebar from "./sidebar.tsx?raw";
import today from "./atlas/Today.tsx?raw";
import atlasSettings from "./screens/AtlasSettings.tsx?raw";
import settings from "./screens/Settings.tsx?raw";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function draw(node: React.ReactNode): HTMLElement {
  const host = document.createElement("div");
  document.body.append(host);
  act(() => createRoot(host).render(node));
  return host;
}

afterEach(() => {
  document.body.innerHTML = "";
  setLang("en");
});

describe("the Alpha mark", () => {
  it("says Alpha in English and Альфа in Russian, with what it means in its title", () => {
    setLang("en");
    const en = draw(<AlphaTag />).querySelector("[data-alpha]")!;
    expect(en.textContent).toBe("Alpha");
    expect(en.className).toContain("beta-tag");
    expect(en.getAttribute("title")).toMatch(/data formats may change/);
    expect(en.getAttribute("title")).toMatch(/export/i);
    setLang("ru");
    const ru = draw(<AlphaTag />).querySelector("[data-alpha]")!;
    expect(ru.textContent).toBe("Альфа");
    expect(ru.getAttribute("title")).toMatch(/экспорт/);
  });

  it("opens the settings with a line that names where the export is", () => {
    setLang("en");
    const note = draw(<AlphaNote />).querySelector("[data-alpha-note]")!;
    expect(note.querySelector("[data-alpha]")?.textContent).toBe("Alpha");
    expect(note.textContent).toMatch(/Memory → Pages → Export/);
  });

  it("stands where a person enters Atlas: the mode button, the mode menu, the mode's header and both settings", () => {
    expect(sidebar).toMatch(/f\.mode === "atlas" && <AlphaTag \/>/);
    expect(sidebar).toMatch(/m === "atlas" \? <AlphaTag \/>/);
    expect(today).toMatch(/title=\{<>\{t\("atlas\.view\.chat"\)\} <AlphaTag \/><\/>\}/);
    expect(atlasSettings).toMatch(/<AlphaNote \/>/);
    expect(settings).toMatch(/sec\.id === "atlas" && <> <AlphaTag \/><\/>/);
  });
});
