/**
 * A saved project holds `words_ref`, not words (format 2.30), and most browser specs do
 * not run on a pull request, so a stale read would first fail the nightly run. Only the
 * project file has a `transcripts` key (API responses say `transcript`), so this follows
 * values from `.transcripts` and reports `words` or `utterances` used on them.
 */
import fs from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

const WEB = path.resolve(import.meta.dirname, "..");
const INLINE = new Set(["words", "utterances"]);

function inlineWordUses(files: Record<string, string>): string[] {
  const options = { noLib: true, noResolve: true };
  const sources = new Map(
    Object.entries(files).map(([name, text]) => [
      name,
      ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true),
    ]),
  );
  const host = ts.createCompilerHost(options);
  host.getSourceFile = (name) => sources.get(name);
  const program = ts.createProgram([...sources.keys()], options, host);
  const checker = program.getTypeChecker();
  const derived = new Set<ts.Symbol>();
  const found = new Set<string>();

  const keyOf = (node: ts.Node): string | undefined => {
    if (ts.isPropertyAccessExpression(node)) return node.name.text;
    if (
      ts.isElementAccessExpression(node) &&
      ts.isStringLiteralLike(node.argumentExpression)
    )
      return node.argumentExpression.text;
    return undefined;
  };
  const fromTranscripts = (node: ts.Node): boolean => {
    if (ts.isIdentifier(node)) {
      const symbol = checker.getSymbolAtLocation(node);
      return symbol !== undefined && derived.has(symbol);
    }
    if (keyOf(node) === "transcripts") return true;
    if (ts.isBinaryExpression(node))
      return fromTranscripts(node.left) || fromTranscripts(node.right);
    if (ts.isConditionalExpression(node))
      return fromTranscripts(node.whenTrue) || fromTranscripts(node.whenFalse);
    if (
      ts.isPropertyAccessExpression(node) ||
      ts.isElementAccessExpression(node) ||
      ts.isCallExpression(node) ||
      ts.isParenthesizedExpression(node) ||
      ts.isNonNullExpression(node) ||
      ts.isAsExpression(node) ||
      ts.isSatisfiesExpression(node) ||
      ts.isAwaitExpression(node)
    )
      return fromTranscripts(node.expression);
    return false;
  };
  const report = (node: ts.Node) => {
    const source = node.getSourceFile();
    const { line } = source.getLineAndCharacterOfPosition(node.getStart());
    found.add(`${source.fileName}:${line + 1}`);
  };
  const bind = (name: ts.BindingName, tainted: boolean) => {
    if (ts.isIdentifier(name)) {
      const symbol = checker.getSymbolAtLocation(name);
      if (symbol && (tainted || name.text === "transcripts"))
        derived.add(symbol);
      return;
    }
    for (const element of name.elements) {
      if (ts.isOmittedExpression(element)) continue;
      const key = (element.propertyName ?? element.name).getText();
      if (tainted && INLINE.has(key)) report(element);
      bind(element.name, tainted || key === "transcripts");
    }
  };
  const written = (node: ts.Node) => {
    if (
      (ts.isPropertyAssignment(node) ||
        ts.isShorthandPropertyAssignment(node)) &&
      INLINE.has(node.name.getText())
    )
      report(node);
    ts.forEachChild(node, written);
  };
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node))
      bind(node.name, !!node.initializer && fromTranscripts(node.initializer));
    if (ts.isForOfStatement(node) && fromTranscripts(node.expression))
      if (ts.isVariableDeclarationList(node.initializer))
        for (const each of node.initializer.declarations) bind(each.name, true);
    if (ts.isCallExpression(node) && fromTranscripts(node.expression))
      for (const argument of node.arguments) {
        if (ts.isArrowFunction(argument) || ts.isFunctionExpression(argument))
          for (const parameter of argument.parameters)
            bind(parameter.name, true);
        else written(argument);
      }
    if (
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      fromTranscripts(node.left)
    )
      written(node.right);
    if (ts.isPropertyAssignment(node) && node.name.getText() === "transcripts")
      written(node.initializer);
    const key = keyOf(node);
    if (
      key &&
      INLINE.has(key) &&
      fromTranscripts((node as ts.PropertyAccessExpression).expression)
    )
      report(node);
    ts.forEachChild(node, visit);
  };
  for (const source of sources.values()) visit(source);
  return [...found];
}

function browserSources(): Record<string, string> {
  const files: Record<string, string> = {};
  for (const root of fs.readdirSync(WEB).filter((d) => d.startsWith("e2e")))
    for (const entry of fs.readdirSync(path.join(WEB, root), {
      recursive: true,
      encoding: "utf8",
    })) {
      const name = `${root}/${entry}`;
      if (!/\.tsx?$/.test(name) || /\/projectWords(\.test)?\.ts$/.test(name))
        continue;
      if (name === "e2e/projectFileWords.test.ts") continue;
      files[name] = fs.readFileSync(path.join(WEB, name), "utf8");
    }
  return files;
}

describe("words in a saved project file", () => {
  it("are read and written only through projectWords", () => {
    expect(inlineWordUses(browserSources())).toEqual([]);
  });

  it.each([
    "const t = data.transcripts.per_track.find((x) => x.id);\nt.words[20].confidence = 1;",
    "data.transcripts.per_track.map((t) => t.words);",
    "for (const t of data.transcripts.per_track) t.words.pop();",
    "const { combined } = data.transcripts;\ncombined.utterances = [];",
    'data["transcripts"].per_track[0]["words"];',
    "data.transcripts.per_track = [{ track_id: 'a', words: [] }];",
    "const doc = { transcripts: { combined: { utterances: [] } } };",
  ])("reports %s", (code) => {
    expect(inlineWordUses({ "a.ts": code })).not.toEqual([]);
  });

  it.each([
    "body.transcript.utterances.flatMap((u) => u.words ?? []);",
    "data.transcripts.per_track[0].words_ref.count;",
    "const t = data.transcripts.per_track[0];\nfunction f(t) { return t.words; }",
  ])("leaves %s", (code) => {
    expect(inlineWordUses({ "a.ts": code })).toEqual([]);
  });
});
