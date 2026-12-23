import ts from "typescript";
import { describe, expect, it } from "vitest";
import { LOAD_EFFECTS, SIDE_EFFECT_RULES } from "../../scripts/loadEffects";
import { importEdges, isTestOrStoryFile } from "./importGraph";
import { sourceFiles } from "./sourceFiles";

const HOOKS_IN =
  /(?:^|\.)(?:subscribe\w*|addEventListener|register\w*|install\w*|on[A-Z]\w*|setInterval|setTimeout|requestAnimationFrame|observe|postMessage|defineProperty|Reflect\.set)$/;

const isStatic = (node: ts.PropertyDeclaration) =>
  node.modifiers?.some((m) => m.kind === ts.SyntaxKind.StaticKeyword) ?? false;

/** Whether a value made at load hooks into something, as `const off = store.subscribe(…)` does. */
function hooksIn(node: ts.Node): boolean {
  if (ts.isClassStaticBlockDeclaration(node)) return true;
  if (ts.isCallExpression(node)) {
    let called: ts.Expression = node.expression;
    while (ts.isParenthesizedExpression(called)) called = called.expression;
    if (
      (ts.isArrowFunction(called) || ts.isFunctionExpression(called)) &&
      hooksIn(called.body)
    )
      return true;
  }
  if (ts.isFunctionLike(node)) return false;
  if (ts.isPropertyDeclaration(node) && !isStatic(node)) return false;
  if (ts.isCallExpression(node) && HOOKS_IN.test(node.expression.getText()))
    return true;
  return ts.forEachChild(node, hooksIn) ?? false;
}

function actsOnLoad(rel: string, text: string): boolean {
  const kind = rel.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const file = ts.createSourceFile(
    rel,
    text,
    ts.ScriptTarget.Latest,
    true,
    kind,
  );
  return file.statements.some((statement) =>
    ts.isVariableStatement(statement) || ts.isClassDeclaration(statement)
      ? hooksIn(statement)
      : !(
          ts.isImportDeclaration(statement) ||
          ts.isExportDeclaration(statement) ||
          ts.isExportAssignment(statement) ||
          ts.isFunctionDeclaration(statement) ||
          ts.isInterfaceDeclaration(statement) ||
          ts.isTypeAliasDeclaration(statement) ||
          ts.isEnumDeclaration(statement) ||
          ts.isModuleDeclaration(statement)
        ),
  );
}

const shipped = [...sourceFiles()].filter(
  ({ rel }) => !isTestOrStoryFile(rel) && !/^(?:test|storybook)\//.test(rel),
);

/** The value the bundler takes for a file: the first rule that matches. */
const kept = (rel: string) =>
  SIDE_EFFECT_RULES.find(({ test }) => test.test(`/repo/gui/web/src/${rel}`))
    ?.sideEffects;

describe("files that act when they load (#6513)", () => {
  it("lists every one, so the build never drops it", () => {
    const acting = shipped.filter((f) => actsOnLoad(f.rel, f.text));
    expect(acting.map((f) => f.rel).sort()).toEqual([...LOAD_EFFECTS].sort());
  }, 20_000); // It parses every shipped file.

  it("lists every file that is imported for its effect alone", () => {
    const bare = shipped.flatMap(({ rel, text }) =>
      [...text.matchAll(/^import "(\.[^"]+)";/gm)]
        .filter(([, path]) => !path?.endsWith(".css"))
        .flatMap(([line]) => importEdges(rel, line).map((edge) => edge.to)),
    );
    expect(bare.length).toBeGreaterThan(1);
    for (const path of bare) expect(LOAD_EFFECTS).toContain(`${path}.ts`);
  });

  it.each([
    ["useDawStore.subscribe(() => {});", true],
    ["const off = useDawStore.subscribe(() => {});", true],
    ["export const stop = [registerThing()];", true],
    ["const off = (() => { window.addEventListener('x', f); })();", true],
    ["class Meter { static { start(); } }", true],
    ["class Meter { static off = store.subscribe(f); }", true],
    ["const tick = setInterval(f, 10);", true],
    ["const set = Reflect.set(window, 'x', 1);", true],
    ["const seen = new Set<string>();", false],
    ["class Meter { off = store.subscribe(f); }", false],
    ["class Meter { start() { store.subscribe(f); } }", false],
    ["const rows = (() => { const a = []; return a; })();", false],
    ["export const wait = () => store.subscribe(() => {});", false],
    ["export function start() { install(); }", false],
  ])("reads %s as %s", (text, expected) => {
    expect(actsOnLoad("utils/x.ts", text)).toBe(expected);
  });

  it("lets the build drop our other scripts, and no stylesheet", () => {
    expect(kept("services/restoreWait.ts")).toBe(true);
    expect(kept("stage/hosts/StageHost.tsx")).toBe(true);
    expect(kept("record/index.ts")).toBe(false);
    expect(kept("stage/hosts/StageHost.css")).toBeUndefined();
  });
});
