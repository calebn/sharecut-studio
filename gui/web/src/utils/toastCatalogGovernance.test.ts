import { readFileSync } from "node:fs";
import { parse } from "@babel/parser";
import * as t from "@babel/types";
import { describe, expect, it } from "vitest";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../test/sourceFiles";
import { isStoryOrTestFile } from "../test/storyGovernance";
import baseline from "./toastCatalogBaseline.json";

// Fast regex prefilter so Babel parses only files that reference `announceStatus`.
const ANNOUNCE_STATUS_RE = /\bannounceStatus\b/;

type BaselineFile = Readonly<{
  api_version: number;
  comment: string;
  files: Readonly<Record<string, number>>;
}>;

const BASELINE: BaselineFile = baseline;

function isExcluded(rel: string): boolean {
  return (
    isStoryOrTestFile(rel) ||
    /\.spec\.[jt]sx?$/.test(rel) ||
    /\.generated\.[jt]sx?$/.test(rel) ||
    rel === "utils/toastCatalog.ts"
  );
}

function unwrap(node: t.Node | null | undefined): t.Node | undefined {
  let current = node ?? undefined;
  while (
    current &&
    (t.isParenthesizedExpression(current) ||
      t.isTSAsExpression(current) ||
      t.isTSTypeAssertion(current) ||
      t.isTSNonNullExpression(current) ||
      t.isTSSatisfiesExpression(current))
  ) {
    current = current.expression;
  }
  return current;
}

function isAnnounceStatusCallee(callee: t.Node): boolean {
  const inner = unwrap(callee);
  if (!inner) return false;
  if (t.isIdentifier(inner)) return inner.name === "announceStatus";
  if (t.isMemberExpression(inner) || t.isOptionalMemberExpression(inner)) {
    return (
      !inner.computed &&
      t.isIdentifier(inner.property) &&
      inner.property.name === "announceStatus"
    );
  }
  return false;
}

function isToastFalseOption(arg: t.Node | null | undefined): boolean {
  const inner = unwrap(arg);
  if (!inner || !t.isObjectExpression(inner)) return false;
  return inner.properties.some((prop) => {
    if (!t.isObjectProperty(prop) || prop.computed) return false;
    const isToastKey =
      (t.isIdentifier(prop.key) && prop.key.name === "toast") ||
      (t.isStringLiteral(prop.key) && prop.key.value === "toast");
    if (!isToastKey) return false;
    const value = unwrap(prop.value);
    return t.isBooleanLiteral(value) && value.value === false;
  });
}

function hasInlineToastLiteral(node: t.Node | null | undefined): boolean {
  const inner = unwrap(node);
  if (!inner) return false;
  if (t.isStringLiteral(inner)) return inner.value.length > 0;
  if (t.isTemplateLiteral(inner)) {
    return (
      inner.quasis.some((q) => (q.value.cooked ?? q.value.raw).length > 0) ||
      inner.expressions.some((expr) => hasInlineToastLiteral(expr))
    );
  }
  if (t.isConditionalExpression(inner)) {
    return (
      hasInlineToastLiteral(inner.consequent) ||
      hasInlineToastLiteral(inner.alternate)
    );
  }
  if (t.isLogicalExpression(inner) || t.isBinaryExpression(inner)) {
    return (
      hasInlineToastLiteral(inner.left) || hasInlineToastLiteral(inner.right)
    );
  }
  // Do not descend into CallExpression arguments such as toastCopy(...) or formatApiError(...).
  return false;
}

export type InlineToastHit = Readonly<{
  rel: string;
  line: number;
  snippet: string;
}>;

export function findInlineToastViolations(
  rel: string,
  text: string,
): InlineToastHit[] {
  if (!ANNOUNCE_STATUS_RE.test(text)) {
    return [];
  }
  const ast = parse(text, {
    sourceType: "module",
    plugins: ["typescript", "jsx"],
  });
  const lines = text.split("\n");
  const hits: InlineToastHit[] = [];
  const record = (node: t.Node) => {
    const line = node.loc?.start.line ?? 0;
    hits.push({
      rel,
      line,
      snippet: (lines[line - 1] ?? "").trim(),
    });
  };

  // Walk Babel AST directly without `@babel/traverse` scope construction.
  const visit = (node: t.Node | null | undefined) => {
    if (!node) return;
    if (
      (t.isCallExpression(node) || t.isOptionalCallExpression(node)) &&
      isAnnounceStatusCallee(node.callee) &&
      !isToastFalseOption(node.arguments[1]) &&
      hasInlineToastLiteral(node.arguments[0])
    ) {
      record(node);
    }

    const keys = t.VISITOR_KEYS[node.type];
    if (!keys) return;
    const recordNode = node as unknown as Record<string, unknown>;
    for (const key of keys) {
      const child = recordNode[key];
      if (Array.isArray(child)) {
        for (const item of child) {
          if (item && typeof item === "object" && "type" in item) {
            visit(item as t.Node);
          }
        }
      } else if (child && typeof child === "object" && "type" in child) {
        visit(child as t.Node);
      }
    }
  };

  visit(ast.program);

  return hits.sort((a, b) => a.line - b.line);
}

let cachedTree:
  | {
      hitsByFile: Map<string, InlineToastHit[]>;
      scanned: string[];
    }
  | undefined;

function scanTree() {
  if (!cachedTree) {
    const hitsByFile = new Map<string, InlineToastHit[]>();
    const scanned: string[] = [];
    for (const file of walkTsFiles(SRC_ROOT)) {
      const rel = srcRelative(file);
      if (isExcluded(rel)) continue;
      scanned.push(rel);
      const text = readFileSync(file, "utf8");
      const hits = findInlineToastViolations(rel, text);
      if (hits.length > 0) hitsByFile.set(rel, hits);
    }
    cachedTree = { hitsByFile, scanned };
  }
  return cachedTree;
}

describe("toast catalog governance", () => {
  it("flags visible announceStatus calls with inline string or template literals", () => {
    const sample = [
      'announceStatus("Saved");',
      "useDawStore.getState().announceStatus(`Copied ${name}`);",
      'store.announceStatus(ok ? "Done" : err);',
      'store.announceStatus(msg || "Fallback");',
      'store.announceStatus(("Prefix: " + detail) as string);',
      'store.announceStatus(("Inline" satisfies string));',
    ].join("\n");

    expect(findInlineToastViolations("sample.ts", sample)).toEqual([
      { rel: "sample.ts", line: 1, snippet: 'announceStatus("Saved");' },
      {
        rel: "sample.ts",
        line: 2,
        snippet: "useDawStore.getState().announceStatus(`Copied ${name}`);",
      },
      {
        rel: "sample.ts",
        line: 3,
        snippet: 'store.announceStatus(ok ? "Done" : err);',
      },
      {
        rel: "sample.ts",
        line: 4,
        snippet: 'store.announceStatus(msg || "Fallback");',
      },
      {
        rel: "sample.ts",
        line: 5,
        snippet: 'store.announceStatus(("Prefix: " + detail) as string);',
      },
      {
        rel: "sample.ts",
        line: 6,
        snippet: 'store.announceStatus(("Inline" satisfies string));',
      },
    ]);
  });

  it("allows toastCopy calls, dynamic expressions, empty strings, and toast:false announcements", () => {
    const sample = [
      'announceStatus(toastCopy("feedback.undoExpired"));',
      'useDawStore.getState().announceStatus(toastCopy("library.preparingExport", name));',
      'store.announceStatus(errorMessage(err), { tone: "error" });',
      "store.announceStatus(dynamicMessage);",
      'store.announceStatus("");',
      'store.announceStatus("Screen reader only", { toast: false });',
      "store.announceStatus(`SR ${stage}`, { tone: 'error', toast: false });",
    ].join("\n");

    expect(findInlineToastViolations("clean.ts", sample)).toEqual([]);
  });

  it("scans non-test web source files and skips toastCatalog.ts", () => {
    const { scanned } = scanTree();
    expect(scanned.length).toBeGreaterThan(200);
    expect(scanned).toContain("feedback/FeedbackToast.tsx");
    expect(scanned).not.toContain("utils/toastCatalog.ts");
    expect(scanned).not.toContain("utils/toastCatalog.test.ts");
  }, 15_000);

  it("forbids new inline toast literals and regressions above toastCatalogBaseline.json", () => {
    const { hitsByFile } = scanTree();
    const regressions: string[] = [];

    for (const [rel, hits] of [...hitsByFile.entries()].sort(([a], [b]) =>
      a.localeCompare(b),
    )) {
      const allowed = BASELINE.files[rel] ?? 0;
      if (hits.length > allowed) {
        const lines = hits.map((h) => `    ${h.rel}:${h.line}: ${h.snippet}`);
        regressions.push(
          `  ${rel}: found ${hits.length} inline toast literal(s), baseline allows ${allowed}:\n${lines.join("\n")}`,
        );
      }
    }

    expect(
      regressions,
      `New or increased inline toast literal(s) in announceStatus(...). Add keys to src/utils/toastCatalog.ts and call toastCopy(...) instead:\n${regressions.join("\n")}`,
    ).toEqual([]);
  });

  it("tightens toastCatalogBaseline.json whenever inline toast literals are migrated", () => {
    const { hitsByFile } = scanTree();
    const stale: string[] = [];

    for (const [rel, expected] of Object.entries(BASELINE.files).sort(
      ([a], [b]) => a.localeCompare(b),
    )) {
      const actual = hitsByFile.get(rel)?.length ?? 0;
      if (expected <= 0 || actual < expected) {
        stale.push(
          `  ${rel}: baseline has ${expected}, actual is ${actual} (update or remove entry)`,
        );
      }
    }

    expect(
      stale,
      `Stale entries in src/utils/toastCatalogBaseline.json — tighten the baseline counts to lock in progress:\n${stale.join("\n")}`,
    ).toEqual([]);
  });
});
