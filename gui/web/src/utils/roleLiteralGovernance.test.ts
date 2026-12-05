import { parse } from "@babel/parser";
import traverse from "@babel/traverse";
import * as t from "@babel/types";
import { describe, expect, it } from "vitest";
import { sourceFiles } from "../test/sourceFiles";
import { isStoryOrTestFile } from "../test/storyGovernance";

const REVIEW_ROLE_LITERALS = new Set([
  "viewer",
  "commenter",
  "editor",
  "suggester",
]);

const GUEST_MODE_LITERALS = new Set(["view", "comment", "edit", "suggest"]);

const EQUALITY_OPERATORS = new Set(["===", "!==", "==", "!="]);

/**
 * Shrink-only allowlist of genuine boundary and display-mapping modules.
 * Every entry must stay non-empty (stale entries fail the suite); migrate
 * permission checks to `can()` / `roleCan()` instead of adding files here.
 */
const ALLOWLIST: ReadonlyMap<string, string> = new Map([
  [
    "stage/edit/script/scriptGuest.ts",
    "Maps guestMode / ScriptGuest display labels for ScriptPane.",
  ],
  [
    "stages/deliver/feedLogic.ts",
    "Defines FeedAccess capability helpers for Deliver listing access.",
  ],
  [
    "state/stageRoutes.ts",
    "Boundary mapper from wire guestMode string to StageRole.",
  ],
  [
    "types/shares.ts",
    "Identifies frozen Listen (viewer) rows for invite-list display.",
  ],
  [
    "utils/roleHint.ts",
    "Maps commenter + frozenReview to publishedCommenter coach-tip text.",
  ],
]);

function isExcluded(rel: string): boolean {
  return (
    isStoryOrTestFile(rel) ||
    /\.spec\.[jt]sx?$/.test(rel) ||
    /\.generated\.[jt]sx?$/.test(rel) ||
    rel === "types/roles.generated.ts"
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
      t.isTSSatisfiesExpression(current) ||
      t.isTSInstantiationExpression(current))
  ) {
    current = current.expression;
  }
  return current;
}

function stringLiteralValue(node: t.Node | null | undefined): string | null {
  const inner = unwrap(node);
  return t.isStringLiteral(inner) ? inner.value : null;
}

function isGuestModeRef(node: t.Node | null | undefined): boolean {
  const inner = unwrap(node);
  if (!inner) return false;
  if (t.isIdentifier(inner)) return inner.name === "guestMode";
  if (t.isMemberExpression(inner) || t.isOptionalMemberExpression(inner)) {
    if (!inner.computed && t.isIdentifier(inner.property)) {
      return inner.property.name === "guestMode";
    }
    if (inner.computed && t.isStringLiteral(inner.property)) {
      return inner.property.value === "guestMode";
    }
  }
  return false;
}

export type RoleLiteralHit = Readonly<{
  rel: string;
  line: number;
  snippet: string;
}>;

export function findRoleLiteralCompares(
  rel: string,
  text: string,
): RoleLiteralHit[] {
  const ast = parse(text, {
    sourceType: "module",
    plugins: ["typescript", "jsx"],
  });
  const lines = text.split("\n");
  const hits: RoleLiteralHit[] = [];
  const record = (node: t.Node) => {
    const line = node.loc?.start.line ?? 0;
    hits.push({
      rel,
      line,
      snippet: (lines[line - 1] ?? "").trim(),
    });
  };

  traverse(ast, {
    BinaryExpression(path) {
      if (!EQUALITY_OPERATORS.has(path.node.operator)) return;
      const leftStr = stringLiteralValue(path.node.left);
      const rightStr = stringLiteralValue(path.node.right);
      if (
        (leftStr !== null && REVIEW_ROLE_LITERALS.has(leftStr)) ||
        (rightStr !== null && REVIEW_ROLE_LITERALS.has(rightStr))
      ) {
        record(path.node);
        return;
      }
      if (
        (rightStr !== null &&
          GUEST_MODE_LITERALS.has(rightStr) &&
          isGuestModeRef(path.node.left)) ||
        (leftStr !== null &&
          GUEST_MODE_LITERALS.has(leftStr) &&
          isGuestModeRef(path.node.right))
      ) {
        record(path.node);
      }
    },
    SwitchCase(path) {
      const testStr = stringLiteralValue(path.node.test);
      if (testStr === null) return;
      if (REVIEW_ROLE_LITERALS.has(testStr)) {
        record(path.node);
        return;
      }
      if (
        GUEST_MODE_LITERALS.has(testStr) &&
        path.parentPath.isSwitchStatement() &&
        isGuestModeRef(path.parentPath.node.discriminant)
      ) {
        record(path.node);
      }
    },
  });

  return hits.sort((a, b) => a.line - b.line);
}

let cachedTree:
  | {
      hitsByFile: Map<string, RoleLiteralHit[]>;
      scanned: string[];
    }
  | undefined;

function scanTree() {
  if (!cachedTree) {
    const hitsByFile = new Map<string, RoleLiteralHit[]>();
    const scanned: string[] = [];
    for (const { rel, text } of sourceFiles()) {
      if (isExcluded(rel)) continue;
      scanned.push(rel);
      const hits = findRoleLiteralCompares(rel, text);
      if (hits.length > 0) hitsByFile.set(rel, hits);
    }
    cachedTree = { hitsByFile, scanned };
  }
  return cachedTree;
}

describe("role-literal comparison governance", () => {
  it("flags raw review-role and guestMode literal comparisons", () => {
    const sample = [
      'if (guest.role === "editor") {}',
      'if (access !== "viewer") {}',
      'switch (r) { case "commenter": break; }',
      'if (guestMode === "edit") {}',
      'if (state.guestMode !== "view") {}',
      'switch (state.guestMode) { case "suggest": break; }',
    ].join("\n");

    expect(findRoleLiteralCompares("sample.ts", sample)).toEqual([
      { rel: "sample.ts", line: 1, snippet: 'if (guest.role === "editor") {}' },
      { rel: "sample.ts", line: 2, snippet: 'if (access !== "viewer") {}' },
      {
        rel: "sample.ts",
        line: 3,
        snippet: 'switch (r) { case "commenter": break; }',
      },
      { rel: "sample.ts", line: 4, snippet: 'if (guestMode === "edit") {}' },
      {
        rel: "sample.ts",
        line: 5,
        snippet: 'if (state.guestMode !== "view") {}',
      },
      {
        rel: "sample.ts",
        line: 6,
        snippet: 'switch (state.guestMode) { case "suggest": break; }',
      },
    ]);
  });

  it("allows capability checks, non-review roles, and non-guestMode mode checks", () => {
    const sample = [
      'if (can("edit", ctx)) {}',
      'if (roleCan(role, "edit")) {}',
      'if (track.role === "dialogue") {}',
      'if (client.role === "agent") {}',
      'if (participant.role === "producer") {}',
      'if (mode === "edit") {}',
      'switch (mode) { case "edit": break; }',
    ].join("\n");

    expect(findRoleLiteralCompares("clean.ts", sample)).toEqual([]);
  });

  it("scans non-test web source files", () => {
    const { scanned } = scanTree();
    expect(scanned.length).toBeGreaterThan(200);
    expect(scanned).toContain("utils/can.ts");
    expect(scanned).not.toContain("types/roles.generated.ts");
  });

  it("has zero role-literal comparisons outside the documented boundary allowlist", () => {
    const { hitsByFile } = scanTree();
    const violations = [...hitsByFile.entries()]
      .filter(([rel]) => !ALLOWLIST.has(rel))
      .flatMap(([, hits]) => hits)
      .map((h) => `  ${h.rel}:${h.line}: ${h.snippet}`);

    expect(
      violations,
      `Forbidden review-role / guestMode literal comparison(s). Use can() / roleCan() / canApplyPass12() instead:\n${violations.join("\n")}`,
    ).toEqual([]);
  });

  it("allowlist contains no stale entries with zero hits", () => {
    const { hitsByFile } = scanTree();
    const stale = [...ALLOWLIST.keys()].filter((rel) => !hitsByFile.has(rel));
    expect(
      stale,
      `Stale allowlist entries (0 hits; remove them):\n${stale.join("\n")}`,
    ).toEqual([]);
  });
});
