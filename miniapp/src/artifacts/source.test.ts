// @vitest-environment jsdom
/// <reference types="vite/client" />
import { describe, expect, it } from "vitest";
import runtime from "../../../daedalus/artifacts/runtime/support.js?raw";
import numbering from "../../../tests/browser/artboard_numbering.html?raw";
import numbered from "../../../tests/browser/artboard_numbering.json";
import { gridCount, gridTemplate, gridUniform } from "./cssvalues";
import { addressOf, addressText, applyOp, editDeclarations, inlineValue, parseDeclarations, parseSource, resolve, liveDiff, tweakDefaults, type Address, type Applied, type Op, type SourceDoc } from "./source";

const HEAD = '<!doctype html>\n<html>\n<head>\n<script src="./support.js"></script>\n<meta charset="utf-8">\n<title>Cart</title>\n<script type="application/json" id="tweaks">\n{"--accent": {"editor": "color", "default": "#1f6feb", "label": "Accent"},\n "--dense": {"editor": "boolean"},\n "--gap": {}}\n</script>\n<style>\n  body { margin: 0; }\n  main > p { color: red; }\n</style>\n</head>\n';
const BODY = [
  "<body>",
  '<main style="width: 390px; display: flex; flex-direction: column;">',
  '  <header class="top" style=\'padding: 16px 20px; font-family: "Inter", sans-serif\'>',
  '    <h1 style="margin:0;font-size:20px">Fish &amp; chips &lt;daily&gt;</h1>',
  "    <span>3 items</span>",
  "  </header>",
  '  <ul style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;">',
  "    <li>One",
  "    <li>Two <b>bold</b>",
  "  </ul>",
  '  <img src="a.png" alt="A &quot;photo&quot;"/>',
  "  <br>",
  "  <table><tr><td>cell</td></tr></table>",
  '  <a href=next.html data-x style=color:red>Next</a>',
  "</main>",
  "</body>",
  "</html>",
].join("\n");
const SOURCE = HEAD + BODY;

function tags(doc: SourceDoc): string[] {
  return doc.elements.map((element) => `${element.tid}:${element.path}:${element.tag}`);
}

function at(doc: SourceDoc, tag: string, nth = 0): Address {
  const found = doc.elements.filter((element) => element.tag === tag)[nth];
  if (!found) throw new Error(`no <${tag}> #${nth}`);
  return addressOf(found);
}

function done(result: Applied): Extract<Applied, { ok: true }> {
  if (!result.ok) throw new Error(`refused: ${result.reason}`);
  return result;
}

function run(doc: SourceDoc, op: Op): Extract<Applied, { ok: true }> {
  return done(applyOp(doc, op));
}

describe("the element index", () => {
  const doc = parseSource(SOURCE);

  it("numbers the elements under <body> depth first, with their paths", () => {
    expect(tags(doc)).toEqual([
      "0:0:main", "1:0/0:header", "2:0/0/0:h1", "3:0/0/1:span", "4:0/1:ul", "5:0/1/0:li", "6:0/1/1:li", "7:0/1/1/0:b",
      "8:0/2:img", "9:0/3:br", "10:0/4:table", "11:0/4/0:tbody", "12:0/4/0/0:tr", "13:0/4/0/0/0:td", "14:0/5:a",
    ]);
    expect(doc.roots).toEqual([0]);
    expect(doc.elements[0].size).toBe(15);
    expect(doc.elements[4].children).toEqual([5, 6]);
  });

  it("knows what was written and what the parser made up", () => {
    const tbody = doc.elements[11];
    expect(tbody.implied).toBe(true);
    expect(doc.elements.filter((element) => element.implied)).toEqual([tbody]);
    const header = doc.elements[1];
    expect(SOURCE.slice(header.start, header.openEnd)).toBe('<header class="top" style=\'padding: 16px 20px; font-family: "Inter", sans-serif\'>');
    expect(SOURCE.slice(header.closeStart!, header.end)).toBe("</header>");
    // An <li> nobody closed ends where the next one starts.
    const li = doc.elements[5];
    expect(li.closeStart).toBeNull();
    expect(SOURCE.slice(li.start, li.end)).toBe("<li>One\n    ");
  });

  it("reads text only where it can be written back as one span", () => {
    expect(doc.elements[2].text).toBe("Fish & chips <daily>");
    expect(doc.elements[3].text).toBe("3 items");
    expect(doc.elements[6].text).toBeNull();
    expect(doc.elements[5].text).toBeNull();
    expect(doc.elements[9].text).toBeNull();
  });

  it("resolves an address only when the number, the path and the tag agree", () => {
    expect(resolve(doc, { tid: 2, path: "0/0/0" })?.tag).toBe("h1");
    expect(resolve(doc, { tid: 2, path: "0/0/0", tag: "h1" })).not.toBeNull();
    expect(resolve(doc, { tid: 2, path: "0/0/1" })).toBeNull();
    expect(resolve(doc, { tid: 2, path: "0/0/0", tag: "h2" })).toBeNull();
    expect(resolve(doc, { tid: 99, path: "0" })).toBeNull();
    expect(addressText("Cart.html", doc.elements[2])).toBe("Cart.html#2:0/0/0");
  });

  it("finds the tweaks block and reads it", () => {
    expect(doc.tweaks?.spec).toEqual({ "--accent": { editor: "color", default: "#1f6feb", label: "Accent" }, "--dense": { editor: "boolean" }, "--gap": {} });
    expect(parseSource("<body><p>x</p></body>").tweaks).toBeNull();
  });

  it("numbers the live document the way the runtime does", () => {
    for (const html of [SOURCE, numbering, "<p>one<p>two<div><svg viewBox='0 0 1 1'><path d='M0 0'/></svg><template><b>not counted</b></template></div><table><td>x", "plain text, no elements", "<body><section><article></article></section></body><p>after the body</p>"]) {
      document.open();
      document.write(html);
      document.close();
      delete (window as unknown as { __daeSupport?: boolean }).__daeSupport;
      new Function(runtime)();
      const address = (window as unknown as { __daeAddress: { of: (element: Element) => { tid: number; path: string } | null; resolve: (tid: number, path: string) => Element | null } }).__daeAddress;
      const live = Array.from(document.body.querySelectorAll("*")).map((element) => {
        const found = address.of(element)!;
        expect(address.resolve(found.tid, found.path)).toBe(element);
        return `${found.tid}:${found.path}:${element.localName}`;
      });
      expect(live).toEqual(tags(parseSource(html)));
    }
  });
});

// One document with what trips a count: something that is not head content inside <head> (the
// parser ends the head there, and the rest of it lands in <body>), void elements, lists whose items
// nobody closed, a paragraph a block ends, a table without its <tbody>, misnested formatting, a
// drawing, a <template>, a form and markup after </html>. Its numbering is written down beside it,
// and the browser check holds a real browser's live document to the same list, so the parser here
// and the one that draws the page are held to one answer.
describe("the numbering fixture", () => {
  const doc = parseSource(numbering);

  it("is numbered as written down", () => {
    expect(tags(doc)).toEqual(numbered);
    // The head ended at <helmet>: it, what it holds and the <style> after it are the body's.
    expect(tags(doc).slice(0, 7)).toEqual(["0:0:helmet", "1:0/0:meta", "2:0/1:link", "3:0/2:style", "4:0/3:title", "5:1:style", "6:2:main"]);
    expect(doc.roots.map((tid) => doc.elements[tid].tag)).toEqual(["helmet", "style", "main", "script", "footer"]);
  });

  it("knows the two elements nobody wrote", () => {
    expect(doc.elements.filter((element) => element.implied).map((element) => `${element.tid}:${element.tag}`)).toEqual(["41:tbody", "51:i"]);
    // The second <i> is the parser's, opened to carry on the italics that `</b>` cut short. It has
    // no tag of its own, so it is not written to; the first one's tag is, and the page loads again
    // because what is written there lands on both.
    const copy = doc.elements[51];
    expect(applyOp(doc, { kind: "style", targets: [addressOf(copy)], props: { color: "red" } })).toEqual({ ok: false, reason: "fixed" });
    expect(applyOp(doc, { kind: "text", target: addressOf(copy), text: "x" })).toEqual({ ok: false, reason: "text" });
    const original = run(doc, { kind: "style", targets: [addressOf(doc.elements[50])], props: { color: "red" } });
    expect(original.doc.source).toContain('<p><b>bold <i style="color: red;">both</b> italic</i> plain</p>');
    expect(original.frame).toBe("reload");
    expect(tags(original.doc)).toEqual(numbered);
  });

  it("edits one of a repeated block and leaves the others byte for byte", () => {
    const card = '<div class="card" style="padding:16px;border:1px solid #ddd">';
    const price = '<b class="price" style="font-size:20px">$9</b>';
    expect(numbering.split(card)).toHaveLength(4);
    const second = at(doc, "b", 1);
    expect(second).toEqual({ tid: 34, path: "2/6/1/2", tag: "b" });
    const styled = run(doc, { kind: "style", targets: [second], props: { color: "#c00" } });
    const parts = styled.doc.source.split(card);
    expect(parts).toHaveLength(4);
    expect(parts[1]).toContain(price);
    expect(parts[2]).toContain('<b class="price" style="font-size:20px;color:#c00">$9</b>');
    expect(parts[3]).toContain(price);
    const where = numbering.indexOf(price, numbering.indexOf(price) + 1);
    expect(styled.doc.source).toBe(`${numbering.slice(0, where)}<b class="price" style="font-size:20px;color:#c00">$9</b>${numbering.slice(where + price.length)}`);
    expect(styled.frame).toEqual([{ type: "preview-style", tid: 34, path: "2/6/1/2", css: "font-size:20px;color:#c00" }]);
    // Words of the third one's label, and the third one's self-closing picture.
    const worded = run(styled.doc, { kind: "text", target: at(doc, "span", 2), text: "Studio" });
    expect(worded.doc.source.split("<span>Plan</span>")).toHaveLength(3);
    expect(worded.doc.source.split(card)[3]).toContain("<span>Studio</span>");
    const pictured = run(worded.doc, { kind: "style", targets: [at(doc, "img", 2)], props: { width: "64px" } });
    expect(pictured.doc.source.split(card)[3]).toContain('style="width:64px;height:48px"/>');
    expect(pictured.doc.source.split(card)[1]).toContain('style="width:48px;height:48px">');
    // A copy of the middle one stands after it; the one after that is pushed on by its four elements.
    const copied = run(doc, { kind: "duplicate", targets: [at(doc, "div", 3)] });
    expect(copied.selection).toEqual([{ tid: 35, path: "2/6/2", tag: "div" }]);
    expect(copied.doc.source.split(card)).toHaveLength(5);
    expect(copied.doc.elements).toHaveLength(doc.elements.length + 4);
    expect(tags(copied.doc)[39]).toBe("39:2/6/3:div");
  });

  it("edits a list item nobody closed, inside a list inside one", () => {
    const deep = at(doc, "li", 3);
    expect(deep).toEqual({ tid: 20, path: "2/5/0/0/1/1/0", tag: "li" });
    const styled = run(doc, { kind: "style", targets: [deep], props: { color: "#c00" } });
    expect(styled.doc.source).toBe(numbering.replace("<ul><li>Deep<li>Deeper</ul>", '<ul><li style="color: #c00;">Deep<li>Deeper</ul>'));
    expect(tags(styled.doc)).toEqual(numbered);
    // Removed, it goes with the words it ran to, and the next item is the list's first.
    const removed = run(doc, { kind: "remove", targets: [deep] });
    expect(removed.doc.source).toBe(numbering.replace("<ul><li>Deep<li>Deeper</ul>", "<ul><li>Deeper</ul>"));
    // The outer item moves with the whole list it holds.
    const moved = run(doc, { kind: "move", target: at(doc, "li", 0), index: 1 });
    expect(moved.doc.elements[13].children.map((tid) => moved.doc.elements[tid].path)).toEqual(["2/5/0", "2/5/1", "2/5/2"]);
    expect(moved.selection).toEqual([{ tid: 16, path: "2/5/1", tag: "li" }]);
    expect(moved.doc.elements[16].size).toBe(8);
  });

  it("writes to what the head's end left in the body, and to what follows </html>", () => {
    const helmet = run(doc, { kind: "attr", targets: [at(doc, "helmet")], name: "data-seen", value: "1" });
    expect(helmet.doc.source).toContain('<helmet data-seen="1">\n  <meta name="theme-color"');
    const footer = run(doc, { kind: "style", targets: [at(doc, "footer")], props: { padding: "16px 32px" } });
    expect(footer.doc.source.endsWith('<footer style="padding:16px 32px">after the end of the body</footer>\n')).toBe(true);
    expect(tags(footer.doc)).toEqual(numbered);
  });
});

describe("a grid's tracks", () => {
  const grid = parseSource('<body><div style="display:grid;gap:8px"><i></i><i></i></div></body>');
  const box = at(grid, "div");

  it("go into the source in the one shape, and come back as the count", () => {
    let doc = grid;
    for (const count of [1, 2, 3, 12, 24]) {
      doc = run(doc, { kind: "style", targets: [box], props: { "grid-template-columns": gridTemplate(count), "grid-template-rows": gridTemplate(count + 1) } }).doc;
      expect(inlineValue(resolve(doc, box), "grid-template-columns")).toBe(`repeat(${count}, minmax(0, 1fr))`);
      expect(gridCount(inlineValue(resolve(doc, box), "grid-template-columns"))).toBe(count);
      expect(gridCount(inlineValue(resolve(doc, box), "grid-template-rows"))).toBe(count + 1);
      expect(gridUniform(inlineValue(resolve(doc, box), "grid-template-rows"))).toBe(true);
    }
    expect(doc.source).toBe('<body><div style="display:grid;gap:8px;grid-template-columns:repeat(24, minmax(0, 1fr));grid-template-rows:repeat(25, minmax(0, 1fr))"><i></i><i></i></div></body>');
    // Taken out again, the style is the one it was.
    expect(run(doc, { kind: "style", targets: [box], props: { "grid-template-columns": null, "grid-template-rows": null } }).doc.source).toBe(grid.source);
  });

  it("are counted, and known not to be the panel's shape, when the agent wrote them another way", () => {
    const written = run(grid, { kind: "style", targets: [box], props: { "grid-template-columns": "1fr 360px" } }).doc;
    const value = inlineValue(resolve(written, box), "grid-template-columns");
    expect(gridCount(value)).toBe(2);
    expect(gridUniform(value)).toBe(false);
  });
});

describe("an inline style", () => {
  it("is read past strings, brackets and comments", () => {
    const found = parseDeclarations('background: url("a;b.png") no-repeat; font-family: "A; B", serif; /* note; */ color: RED !important; --x: {a;b}; junk;');
    expect(found.map((item) => [item.name, item.value, item.important])).toEqual([
      ["background", 'url("a;b.png") no-repeat', false],
      ["font-family", '"A; B", serif', false],
      ["color", "RED", true],
      ["--x", "{a;b}", false],
    ]);
  });

  it("keeps every other declaration, its order and the way the style is written", () => {
    expect(editDeclarations("width: 390px; display: flex; flex-direction: column;", { display: "grid" })).toBe("width: 390px; display: grid; flex-direction: column;");
    expect(editDeclarations("width: 390px; display: flex;", { gap: "8px" })).toBe("width: 390px; display: flex; gap: 8px;");
    expect(editDeclarations("margin:0;font-size:20px", { "font-size": "24px", color: "#111" })).toBe("margin:0;font-size:24px;color:#111");
    expect(editDeclarations("margin:0;font-size:20px", { margin: null })).toBe("font-size:20px");
    expect(editDeclarations("a: 1;\n      b: 2;\n      c: 3;", { b: null, d: "4" })).toBe("a: 1;\n      c: 3;\n      d: 4;");
    expect(editDeclarations("", { color: "red", opacity: "0.5" })).toBe("color: red; opacity: 0.5;");
    expect(editDeclarations("color: red;", { color: null })).toBe("");
    expect(editDeclarations("color: red !important; color: blue", { color: "green" })).toBe("color: green");
    expect(editDeclarations("color: red !important", { color: "green" })).toBe("color: green !important");
    expect(editDeclarations("color: red; junk; top: 0", { top: "4px" })).toBe("color: red; junk; top: 4px");
  });

  it("is a round trip: set then removed gives the text back", () => {
    for (const text of ["width: 390px; display: flex;", "margin:0;font-size:20px", 'padding: 16px 20px; font-family: "Inter", sans-serif', ""]) {
      const set = editDeclarations(text, { "letter-spacing": "0.5px" });
      expect(inlineOf(set, "letter-spacing")).toBe("0.5px");
      expect(editDeclarations(set, { "letter-spacing": null })).toBe(text);
    }
  });

  it("moves a property past a shorthand that would overrule it", () => {
    expect(editDeclarations("background-color: red; background: var(--accent);", { "background-color": "blue" })).toBe("background: var(--accent); background-color: blue;");
    expect(editDeclarations("background: var(--accent); background-color: red;", { "background-color": "blue" })).toBe("background: var(--accent); background-color: blue;");
  });
});

function inlineOf(style: string, name: string): string | null {
  return inlineValue(parseSource(`<body><div style="${style.replace(/"/g, "&quot;")}"></div></body>`).elements[0], name);
}

describe("edits as splices of the source", () => {
  const doc = parseSource(SOURCE);

  it("sets a style in place and leaves every other byte alone", () => {
    const result = run(doc, { kind: "style", targets: [at(doc, "main")], props: { background: "#fafafa", width: "400px" } });
    expect(result.doc.source).toBe(SOURCE.replace("width: 390px; display: flex; flex-direction: column;", "width: 400px; display: flex; flex-direction: column; background: #fafafa;"));
    expect(result.frame).toEqual([{ type: "preview-style", tid: 0, path: "0", css: "width: 400px; display: flex; flex-direction: column; background: #fafafa;" }]);
    // And back: the original text, byte for byte.
    const back = run(result.doc, { kind: "style", targets: [at(result.doc, "main")], props: { background: null, width: "390px" } });
    expect(back.doc.source).toBe(SOURCE);
  });

  it("keeps the quotes an attribute was written with, and escapes what would end it", () => {
    const single = run(doc, { kind: "style", targets: [at(doc, "header")], props: { "font-family": "'Fira Sans', \"Inter\"" } });
    expect(single.doc.source).toContain("<header class=\"top\" style='padding: 16px 20px; font-family: &#39;Fira Sans&#39;, \"Inter\"'>");
    expect(inlineValue(resolve(single.doc, at(doc, "header")), "font-family")).toBe("'Fira Sans', \"Inter\"");
    const unquoted = run(doc, { kind: "style", targets: [at(doc, "a")], props: { color: "blue", "font-family": '"A B"' } });
    expect(unquoted.doc.source).toContain('<a href=next.html data-x style="color:blue;font-family:&quot;A B&quot;">Next</a>');
    expect(inlineValue(resolve(unquoted.doc, at(doc, "a")), "font-family")).toBe('"A B"');
  });

  it("adds a style attribute where there was none, and takes the last declaration's attribute away", () => {
    const span = run(doc, { kind: "style", targets: [at(doc, "span")], props: { color: "#5b6270" } });
    expect(span.doc.source).toContain('<span style="color: #5b6270;">3 items</span>');
    expect(run(span.doc, { kind: "style", targets: [at(doc, "span")], props: { color: null } }).doc.source).toBe(SOURCE);
    // After the last attribute of a tag written as self-closing, and of a void one.
    const img = run(doc, { kind: "style", targets: [at(doc, "img")], props: { width: "64px" } });
    expect(img.doc.source).toContain('<img src="a.png" alt="A &quot;photo&quot;" style="width: 64px;"/>');
    const br = run(doc, { kind: "style", targets: [at(doc, "br")], props: { display: "none" } });
    expect(br.doc.source).toContain('<br style="display: none;">');
    expect(tags(br.doc)).toEqual(tags(doc));
  });

  it("styles several elements in one edit", () => {
    const result = run(doc, { kind: "style", targets: [at(doc, "li", 1), at(doc, "li", 0)], props: { color: "red" } });
    expect(result.doc.source).toContain('<li style="color: red;">One\n    <li style="color: red;">Two <b>bold</b>');
    expect(result.frame).toHaveLength(2);
  });

  it("leaves a <style> in the head exactly as written", () => {
    const head = SOURCE.slice(0, SOURCE.indexOf("<body>"));
    let current = doc;
    for (const op of [
      { kind: "style", targets: [at(doc, "h1")], props: { color: "red" } },
      { kind: "text", target: at(doc, "span"), text: "4 items" },
      { kind: "duplicate", targets: [at(doc, "header")] },
    ] as Op[]) current = run(current, op).doc;
    expect(current.source.slice(0, current.source.indexOf("<body>"))).toBe(head);
  });

  it("replaces an element's words, escaping what markup would read", () => {
    const result = run(doc, { kind: "text", target: at(doc, "h1"), text: "Fish & chips <b>now</b>\u00a0& peas" });
    expect(result.doc.source).toContain('<h1 style="margin:0;font-size:20px">Fish &amp; chips &lt;b&gt;now&lt;/b&gt;&nbsp;&amp; peas</h1>');
    expect(resolve(result.doc, at(doc, "h1"))?.text).toBe("Fish & chips <b>now</b>\u00a0& peas");
    expect(tags(result.doc)).toEqual(tags(doc));
    // The same words are no edit at all.
    expect(run(doc, { kind: "text", target: at(doc, "h1"), text: "Fish & chips <daily>" }).changed).toBe(false);
    // An element with markup inside is not text to replace.
    expect(applyOp(doc, { kind: "text", target: at(doc, "li", 1), text: "x" })).toEqual({ ok: false, reason: "text" });
  });

  it("sets and removes attributes", () => {
    const set = run(doc, { kind: "attr", targets: [at(doc, "a")], name: "href", value: "done.html?a=1&b=2" });
    expect(set.doc.source).toContain('<a href="done.html?a=1&amp;b=2" data-x style=color:red>Next</a>');
    const added = run(doc, { kind: "attr", targets: [at(doc, "span")], name: "title", value: 'say "hi"' });
    expect(added.doc.source).toContain('<span title="say &quot;hi&quot;">3 items</span>');
    const removed = run(doc, { kind: "attr", targets: [at(doc, "a")], name: "data-x", value: null });
    expect(removed.doc.source).toContain("<a href=next.html style=color:red>Next</a>");
    expect(run(doc, { kind: "attr", targets: [at(doc, "span")], name: "title", value: null }).changed).toBe(false);
  });

  it("hides an element and gives it back as it was displayed", () => {
    const hidden = run(doc, { kind: "hide", target: at(doc, "ul"), hidden: true });
    expect(hidden.doc.source).toContain('<ul style="display: none; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;" data-dae-display="grid">');
    expect(run(hidden.doc, { kind: "hide", target: at(doc, "ul"), hidden: false }).doc.source).toBe(SOURCE);
    const plain = run(doc, { kind: "hide", target: at(doc, "span"), hidden: true });
    expect(plain.doc.source).toContain('<span style="display: none;">3 items</span>');
    expect(run(plain.doc, { kind: "hide", target: at(doc, "span"), hidden: false }).doc.source).toBe(SOURCE);
  });

  it("removes an element with everything in it, and chooses its parent", () => {
    const result = run(doc, { kind: "remove", targets: [at(doc, "header"), at(doc, "h1")] });
    expect(result.doc.source).toBe(SOURCE.replace(/ {2}<header[\s\S]*<\/header>\n/, ""));
    expect(result.doc.elements).toHaveLength(doc.elements.length - 3);
    expect(result.selection).toEqual([{ tid: 0, path: "0", tag: "main" }]);
    expect(result.frame).toEqual([{ type: "dom", op: "remove", items: [{ tid: 1, path: "0/0" }] }]);
    const inline = parseSource("<body><p>a <b>b</b> c</p></body>");
    expect(run(inline, { kind: "remove", targets: [at(inline, "b")] }).doc.source).toBe("<body><p>a  c</p></body>");
  });

  it("duplicates an element after itself and chooses the copy", () => {
    const result = run(doc, { kind: "duplicate", targets: [at(doc, "header")] });
    const header = SOURCE.slice(doc.elements[1].start, doc.elements[1].end);
    expect(result.doc.source).toBe(SOURCE.replace(header, `${header}\n  ${header}`));
    expect(result.selection).toEqual([{ tid: 4, path: "0/1", tag: "header" }]);
    expect(result.doc.elements).toHaveLength(doc.elements.length + 3);
    // Two at once: each copy's number counts the copies made before it.
    const both = run(doc, { kind: "duplicate", targets: [at(doc, "span"), at(doc, "img")] });
    expect(both.selection).toEqual([{ tid: 4, path: "0/0/2", tag: "span" }, { tid: 10, path: "0/3", tag: "img" }]);
    // An element nobody closed is copied with what it runs to.
    const open = run(doc, { kind: "duplicate", targets: [at(doc, "li", 0)] });
    expect(open.doc.source).toContain("<li>One\n    <li>One\n    <li>Two <b>bold</b>");
  });

  it("wraps neighbours in one box, and refuses what are not neighbours", () => {
    const result = run(doc, { kind: "wrap", targets: [at(doc, "span"), at(doc, "h1")], css: "display: flex; gap: 8px;" });
    expect(result.doc.source).toContain('<div style="display: flex; gap: 8px;"><h1 style="margin:0;font-size:20px">Fish &amp; chips &lt;daily&gt;</h1>\n    <span>3 items</span></div>');
    expect(result.selection).toEqual([{ tid: 2, path: "0/0/0", tag: "div" }]);
    expect(tags(result.doc).slice(2, 5)).toEqual(["2:0/0/0:div", "3:0/0/0/0:h1", "4:0/0/0/1:span"]);
    expect(applyOp(doc, { kind: "wrap", targets: [at(doc, "header"), at(doc, "img")], css: "display: flex;" })).toEqual({ ok: false, reason: "siblings" });
    expect(applyOp(doc, { kind: "wrap", targets: [at(doc, "h1"), at(doc, "ul")], css: "display: flex;" })).toEqual({ ok: false, reason: "siblings" });
  });

  it("refuses an edit that would parse into another tree", () => {
    // A <div> round a table row is moved out of the table by the parser.
    expect(applyOp(doc, { kind: "wrap", targets: [at(doc, "tr")], css: "display: flex;" })).toEqual({ ok: false, reason: "reparse" });
    // A <div> inside a <p> ends the paragraph.
    const para = parseSource("<body><p>a <span>b</span></p></body>");
    expect(applyOp(para, { kind: "wrap", targets: [at(para, "span")], css: "display: flex;" })).toEqual({ ok: false, reason: "reparse" });
    // What the parser made up has no text of its own.
    expect(applyOp(doc, { kind: "style", targets: [at(doc, "tbody")], props: { color: "red" } })).toEqual({ ok: false, reason: "fixed" });
    expect(applyOp(doc, { kind: "remove", targets: [at(doc, "tbody")] })).toEqual({ ok: false, reason: "fixed" });
    // What the parser had to move is styled where it was written, and not moved again.
    const fostered = parseSource("<body><table><div>moved</div><tr><td>x</td></tr></table></body>");
    expect(fostered.elements.map((element) => `${element.tag}:${element.sound}`)).toEqual(["div:true", "table:false", "tbody:false", "tr:false", "td:false"]);
    expect(applyOp(fostered, { kind: "remove", targets: [at(fostered, "table")] })).toEqual({ ok: false, reason: "fixed" });
    expect(run(fostered, { kind: "style", targets: [at(fostered, "td")], props: { color: "red" } }).doc.source).toContain('<td style="color: red;">');
  });

  it("refuses an address that is stale", () => {
    expect(applyOp(doc, { kind: "style", targets: [{ tid: 3, path: "0/0/0", tag: "span" }], props: { color: "red" } })).toEqual({ ok: false, reason: "stale" });
    expect(applyOp(doc, { kind: "remove", targets: [{ tid: 3, path: "0/0/1", tag: "p" }] })).toEqual({ ok: false, reason: "stale" });
  });

  it("moves an element among its siblings, leaving what stands between them", () => {
    const result = run(doc, { kind: "move", target: at(doc, "ul"), index: 0 });
    const header = SOURCE.slice(doc.elements[1].start, doc.elements[1].end);
    const list = SOURCE.slice(doc.elements[4].start, doc.elements[4].end);
    expect(result.doc.source).toBe(SOURCE.replace(`${header}\n  ${list}`, `${list}\n  ${header}`));
    expect(result.selection).toEqual([{ tid: 1, path: "0/0", tag: "ul" }]);
    expect(result.frame).toEqual([{ type: "dom", op: "move", tid: 4, path: "0/1", index: 0 }]);
    const down = run(doc, { kind: "move", target: at(doc, "header"), index: 2 });
    expect(down.doc.elements[0].children.map((tid) => down.doc.elements[tid].tag)).toEqual(["ul", "img", "header", "br", "table", "a"]);
    expect(down.selection).toEqual([{ tid: 6, path: "0/2", tag: "header" }]);
    expect(run(doc, { kind: "move", target: at(doc, "header"), index: 0 }).changed).toBe(false);
  });

  it("writes a tweak's default into the block and nothing else", () => {
    const result = run(doc, { kind: "tweaks", values: { "--accent": "#e8251a", "--dense": true, "--gap": 8, "--unknown": 1 } });
    expect(result.doc.source).toBe(
      SOURCE.replace('"default": "#1f6feb"', '"default": "#e8251a"').replace('{"editor": "boolean"}', '{"editor": "boolean", "default": true}').replace('"--gap": {}', '"--gap": {"default": 8}'),
    );
    expect(result.doc.tweaks?.spec?.["--dense"]).toEqual({ editor: "boolean", default: true });
    expect(tweakDefaults('{"--t": {"editor": "text", "default": "a"}}', { "--t": "</script>" })).toBe('{"--t": {"editor": "text", "default": "\\u003c/script>"}}');
    expect(applyOp(parseSource("<body></body>"), { kind: "tweaks", values: { "--a": 1 } })).toEqual({ ok: false, reason: "tweaks" });
  });
});

describe("what the page is told", () => {
  it("is each changed style, attribute and word when two sources differ in those only", () => {
    const before = parseSource(SOURCE);
    const after = parseSource(SOURCE.replace("margin:0;font-size:20px", "margin:0;font-size:28px").replace("<span>3 items</span>", '<span style="color: red">3 items</span>'));
    expect(liveDiff(before, after)).toEqual([
      { type: "preview-style", tid: 2, path: "0/0/0", css: "margin:0;font-size:28px" },
      { type: "preview-style", tid: 3, path: "0/0/1", css: "color: red" },
    ]);
    expect(liveDiff(after, before)).toEqual([
      { type: "preview-style", tid: 2, path: "0/0/0", css: "margin:0;font-size:20px" },
      { type: "preview-style", tid: 3, path: "0/0/1", css: "" },
    ]);
    // Words, as the page shows them and not as the source escapes them; an attribute set and taken off.
    expect(liveDiff(before, parseSource(SOURCE.replace("3 items", "4 &amp; more")))).toEqual([{ type: "dom", op: "text", tid: 3, path: "0/0/1", text: "4 & more" }]);
    expect(liveDiff(before, parseSource(SOURCE.replace('class="top"', 'class="bar" hidden')))).toEqual([
      { type: "dom", op: "attr", tid: 1, path: "0/0", name: "class", value: "bar" },
      { type: "dom", op: "attr", tid: 1, path: "0/0", name: "hidden", value: "" },
    ]);
    expect(liveDiff(before, parseSource(SOURCE.replace(" data-x", "")))).toEqual([{ type: "dom", op: "attr", tid: 14, path: "0/5", name: "data-x", value: null }]);
    // The same page written another way is nothing to tell.
    expect(liveDiff(before, parseSource(SOURCE.replace("style=color:red", 'style="color:red"')))).toEqual([]);
  });

  it("undoes a hidden element, a word and a style without loading the page again", () => {
    const doc = parseSource(SOURCE);
    for (const op of [
      { kind: "hide", target: at(doc, "ul"), hidden: true },
      { kind: "text", target: at(doc, "span"), text: "4 items" },
      { kind: "style", targets: [at(doc, "h1")], props: { color: "red" } },
      { kind: "attr", targets: [at(doc, "a")], name: "href", value: "done.html" },
    ] as Op[]) {
      const made = run(doc, op);
      const back = run(made.doc, { kind: "replace", source: SOURCE });
      expect(back.frame).not.toBe("reload");
      expect(back.frame).toHaveLength(made.frame.length);
    }
  });

  it("is a reload when anything else differs", () => {
    const before = parseSource(SOURCE);
    // A rule in the head, an element gone, words beside an element, a script's address.
    expect(liveDiff(before, parseSource(SOURCE.replace("color: red; }", "color: blue; }")))).toBeNull();
    expect(liveDiff(before, parseSource(SOURCE.replace("<span>3 items</span>", "")))).toBeNull();
    expect(liveDiff(before, parseSource(SOURCE.replace("Two <b>", "Three <b>")))).toBeNull();
    const scripted = parseSource('<body><p>a</p><script src="a.js"></script></body>');
    expect(liveDiff(scripted, parseSource('<body><p>a</p><script src="b.js"></script></body>'))).toBeNull();
    const removed = run(before, { kind: "remove", targets: [at(before, "span")] });
    expect(run(removed.doc, { kind: "replace", source: SOURCE }).frame).toBe("reload");
  });
});
