/**
 * One-off: points title assertions and queries in tests and stories at the drawn tip.
 *
 *   npx vite-node scripts/codemod-title-tests.ts
 */
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SRC = join(ROOT, "src");
const E2E = [
  "e2e",
  "e2e-compat",
  "e2e-storybook",
  "e2e-video-upload",
  "e2e-real-store",
];

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return files(path);
    return /\.tsx?$/.test(path) ? [path] : [];
  });
}

const targets = [
  ...files(SRC).filter((p) =>
    /\.(test|stories)\.tsx?$|\/(test|storybook)\//.test(p),
  ),
  ...E2E.flatMap((dir) => files(join(ROOT, dir))),
];

type Edit = { start: number; end: number; text: string };
const isTitle = (node: ts.Node | undefined) =>
  node !== undefined && ts.isStringLiteral(node) && node.text === "title";

let total = 0;
for (const path of targets) {
  const code = readFileSync(path, "utf8");
  const file = ts.createSourceFile(path, code, ts.ScriptTarget.Latest, true);
  const inSrc = path.startsWith(SRC);
  const story = /\.stories\.|\/storybook\//.test(path);
  const edits: Edit[] = [];
  const need = new Set<string>();
  const set = (node: ts.Node, text: string) =>
    edits.push({ start: node.getStart(), end: node.end, text });
  const visit = (node: ts.Node) => {
    ts.forEachChild(node, visit);
    if (ts.isStringLiteralLike(node) && /\[title[\]~^$*|=]/.test(node.text)) {
      set(node, node.getText().replace(/\[title(?=[\]~^$*|=])/g, "[data-tip"));
      return;
    }
    if (
      !ts.isCallExpression(node) ||
      !ts.isPropertyAccessExpression(node.expression)
    )
      return;
    const { name, expression: target } = node.expression;
    const [first, second] = node.arguments;
    if (name.text === "getAttribute" && isTitle(first)) {
      set(first!, '"data-tip"');
    } else if (name.text === "toHaveAttribute" && isTitle(first)) {
      const call = ts.isCallExpression(target) ? target : undefined;
      if (
        inSrc &&
        !story &&
        second &&
        call?.expression.getText() === "expect"
      ) {
        need.add("expectTip");
        set(
          node,
          `expectTip(${call.arguments[0]!.getText()}, ${second.getText()})`,
        );
      } else {
        set(first!, '"data-tip"');
      }
    } else if (inSrc && /^(get|query|find)(All)?ByTitle$/.test(name.text)) {
      const helper = name.text.replace("Title", "Tip");
      need.add(helper);
      let container: string | undefined;
      if (target.getText() === "screen") container = "document.body";
      else if (
        ts.isCallExpression(target) &&
        target.expression.getText() === "within"
      ) {
        container = target.arguments[0]!.getText();
      }
      if (!container) return console.log(`by hand: ${path} ${node.getText()}`);
      const args = node.arguments.map((a) => a.getText());
      set(node, `${helper}(${[container, ...args].join(", ")})`);
    }
  };
  visit(file);
  if (edits.length === 0) continue;
  total += edits.length;
  let out = code;
  // Outer edits wrap inner ones, so an outer edit reads the text the inner one left.
  const sorted = edits.sort((a, b) => b.start - a.start);
  const done: Edit[] = [];
  for (const edit of sorted) {
    const inner = done.filter(
      (e) => e.start >= edit.start && e.end <= edit.end,
    );
    if (inner.length > 0)
      throw new Error(`${path}: nested edit at ${edit.start}: ${edit.text}`);
    out = out.slice(0, edit.start) + edit.text + out.slice(edit.end);
    done.push(edit);
  }
  for (const [module, names] of [
    ["expectTip", [...need].filter((n) => n === "expectTip")],
    ["tipQueries", [...need].filter((n) => n !== "expectTip")],
  ] as const) {
    if (names.length === 0) continue;
    let specifier = relative(dirname(path), join(SRC, "test", module));
    if (!specifier.startsWith(".")) specifier = `./${specifier}`;
    const parsed = ts.createSourceFile(path, out, ts.ScriptTarget.Latest, true);
    const last = parsed.statements.filter(ts.isImportDeclaration).at(-1);
    const at = last ? last.end : 0;
    out = `${out.slice(0, at)}\nimport { ${names.sort().join(", ")} } from "${specifier}";${out.slice(at)}`;
  }
  writeFileSync(path, out);
}
console.log(`${total} edits`);
