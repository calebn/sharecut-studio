/**
 * One-off: moves every remaining JSX `title` tooltip to the shared tip engine and prints one manifest row per site.
 *
 *   npx vite-node scripts/codemod-title-to-tip.ts <manifest.tsv>
 */
import {
  appendFileSync,
  readdirSync,
  readFileSync,
  writeFileSync,
} from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const SRC = fileURLToPath(new URL("../src", import.meta.url));
/** Components that take `tip`, by the file that declares them. Other `title` props are headings or data. */
const TIPPED: Record<string, string> = {
  Button: "Button",
  ToggleButton: "ToggleButton",
  CommandButton: "CommandButton",
  CloseButton: "CloseButton",
  MenuItem: "Menu",
  CommandMenuItem: "CommandMenuItem",
  Pill: "Pill",
  SelectionObject: "SelectionObject",
  Avatar: "Avatar",
};
const GLYPHS = new Set(["Icon", "SystemIcon"]);

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx$/.test(path) &&
      !/\.(test|stories)\.|\/(test|storybook)\//.test(path)
      ? [path]
      : [];
  });
}

type Edit = { start: number; end: number; text: string };

function importsFrom(file: ts.SourceFile, name: string): string | undefined {
  for (const statement of file.statements) {
    if (!ts.isImportDeclaration(statement)) continue;
    const bindings = statement.importClause?.namedBindings;
    if (!bindings || !ts.isNamedImports(bindings)) continue;
    if (bindings.elements.some((element) => element.name.text === name)) {
      return (statement.moduleSpecifier as ts.StringLiteral).text;
    }
  }
  return undefined;
}

const squash = (text: string) => text.replace(/\s+/g, " ").trim();

function valueOf(attribute: ts.JsxAttribute): string {
  const init = attribute.initializer!;
  if (ts.isStringLiteral(init)) return init.getText();
  return (init as ts.JsxExpression).expression!.getText();
}

/** The text the element always shows, when it is one string or expression beside its icons. */
function shownText(node: ts.JsxOpeningElement | ts.JsxSelfClosingElement) {
  if (!ts.isJsxOpeningElement(node)) return undefined;
  const children = node.parent.children.filter((child) => {
    if (ts.isJsxText(child)) return child.text.trim() !== "";
    if (ts.isJsxSelfClosingElement(child)) {
      return !GLYPHS.has(child.tagName.getText());
    }
    return !(ts.isJsxExpression(child) && !child.expression);
  });
  const [only] = children;
  if (children.length !== 1 || !only) return undefined;
  if (ts.isJsxText(only)) return JSON.stringify(only.text.trim());
  if (ts.isJsxExpression(only)) return only.expression!.getText();
  return undefined;
}

/** A describedby written beside the tip, which `tip()` has to be handed so it wins. */
function ownDescription(attribute: ts.JsxAttributeLike): string | undefined {
  if (ts.isJsxSpreadAttribute(attribute)) {
    const text = attribute.expression.getText();
    return /describedBy|DescribedBy/.test(text) ? text : undefined;
  }
  if (attribute.name.getText() !== "aria-describedby") return undefined;
  const init = attribute.initializer!;
  const value = ts.isStringLiteral(init)
    ? init.getText()
    : (init as ts.JsxExpression).expression!.getText();
  return `{ "aria-describedby": ${value} }`;
}

function addImport(code: string, path: string): string {
  let specifier = relative(dirname(path), join(SRC, "ui/tip"));
  if (!specifier.startsWith(".")) specifier = `./${specifier}`;
  const used = ["tip", "tipUnless", "readTip"].filter((name) =>
    new RegExp(`\\b${name}\\(`).test(code),
  );
  if (path.endsWith("/ui/tip.ts") || used.length === 0) return code;
  const file = ts.createSourceFile(path, code, ts.ScriptTarget.Latest, true);
  const missing = used.filter((name) => !importsFrom(file, name));
  if (missing.length === 0) return code;
  const last = file.statements.filter(ts.isImportDeclaration).at(-1);
  const at = last ? last.end : 0;
  return `${code.slice(0, at)}\nimport { ${missing.join(", ")} } from "${specifier}";${code.slice(at)}`;
}

const manifest = process.argv.at(-1)!;
const rows: string[] = [];

for (const path of sources(SRC)) {
  const code = readFileSync(path, "utf8");
  const file = ts.createSourceFile(
    path,
    code,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  const edits: Edit[] = [];
  const visit = (node: ts.Node) => {
    ts.forEachChild(node, visit);
    if (!ts.isJsxOpeningElement(node) && !ts.isJsxSelfClosingElement(node))
      return;
    const tag = node.tagName.getText();
    const attributes = node.attributes.properties;
    const named = (name: string) =>
      attributes.find(
        (a): a is ts.JsxAttribute =>
          ts.isJsxAttribute(a) && a.name.getText() === name,
      );
    const title = named("title");
    if (!title) return;
    const host = /^[a-z]/.test(tag);
    const from = TIPPED[tag];
    const tipped =
      from !== undefined &&
      (new RegExp(`(^|/)(${from}|ui|system)$`).test(
        importsFrom(file, tag) ?? "",
      ) ||
        path.endsWith(`/${from}.tsx`));
    if (tag === "iframe" || (!host && !tipped)) return;
    const value = valueOf(title);
    const label = named("aria-label");
    const said =
      (label && squash(valueOf(label)) === squash(value)) ||
      squash(shownText(node) ?? "") === squash(value);
    const line = file.getLineAndCharacterOfPosition(title.getStart()).line + 1;
    const mode = said ? "drawnOnly" : "tip";
    const owns = attributes.flatMap((a) => ownDescription(a) ?? []);
    if (owns.length > 1)
      throw new Error(`${path}:${line} has two descriptions`);
    rows.push(
      [
        relative(SRC, path),
        line,
        tag,
        mode,
        owns.length ? "own" : "",
        squash(value),
      ].join("\t"),
    );
    if (!host) {
      const spec = said ? `{ text: ${value}, drawnOnly: true }` : value;
      edits.push({
        start: title.getStart(),
        end: title.end,
        text: !said && value.startsWith('"') ? `tip=${value}` : `tip={${spec}}`,
      });
      return;
    }
    const spec = said ? `{ text: ${value}, drawnOnly: true }` : value;
    const own = owns[0] ? `, ${owns[0]}` : "";
    edits.push({ start: title.getFullStart(), end: title.end, text: "" });
    for (const a of attributes) {
      if (ownDescription(a))
        edits.push({ start: a.getFullStart(), end: a.end, text: "" });
    }
    const end = node.attributes.end;
    edits.push({ start: end, end, text: ` {...tip(${spec}${own})}` });
  };
  visit(file);
  let out = code;
  for (const edit of edits.sort((a, b) => b.start - a.start || b.end - a.end)) {
    out = out.slice(0, edit.start) + edit.text + out.slice(edit.end);
  }
  out = addImport(out, path);
  if (out !== code) writeFileSync(path, out);
}

appendFileSync(manifest, rows.map((row) => `${row}\n`).join(""));
console.log(`${rows.length} sites`);
