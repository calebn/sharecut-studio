import { describe, expect, it } from "vitest";
import branches from "../../../../config/branches.json";
import {
  type PullRequestEvent,
  readsFiles,
  selectVitest,
} from "../../scripts/vitestSelection";

const pr = (base = branches.base, head = "claude/topic"): PullRequestEvent => ({
  pull_request: { base: { ref: base }, head: { ref: head } },
});

const select = (
  changed: string[],
  event = pr(),
  eventName: string | undefined = "pull_request",
) =>
  selectVitest(
    eventName,
    event,
    branches.base,
    () => changed,
    () => ["gui/web/src/a.test.ts", "gui/web/src/test/setup.ts"],
  );

describe("Vitest selection", () => {
  it("runs what a pull request changes and every file reader but setup", () => {
    expect(select(["gui/web/src/x.ts", "docs/y.md"])).toMatchObject({
      full: false,
      files: ["gui/web/src/x.ts", "docs/y.md", "gui/web/src/a.test.ts"],
    });
  });

  it("runs everything outside a pull request into the base branch", () => {
    const src = ["gui/web/src/x.ts"];
    expect(select(src, pr(), "push").full).toBe(true);
    expect(select(src, pr(), "workflow_dispatch").full).toBe(true);
    expect(select(src, pr(branches.release)).full).toBe(true);
    expect(select(src, pr(branches.base, "release-please--x")).full).toBe(true);
    expect(select(src, {}).full).toBe(true);
  });

  it.each([
    "gui/web/package-lock.json",
    "gui/web/vitest.config.ts",
    "gui/web/scripts/run-vitest.ts",
    "gui/web/.storybook/preview.ts",
    "gui/web/src/test/setup.ts",
    "gui/web/src/styles/partials/system-player-ab.css",
    ".github/workflows/test.yml",
  ])("runs everything when %s changes", (file) => {
    expect(select(["gui/web/src/x.ts", file]).full).toBe(true);
  });

  it("knows the modules the import graph cannot follow", () => {
    expect(readsFiles('import { readFileSync } from "node:fs";')).toBe(true);
    expect(readsFiles('import fs from "fs/promises";')).toBe(true);
    expect(readsFiles('await import("node:child_process")')).toBe(true);
    expect(readsFiles('glob("./*.py", { query: "?raw" })')).toBe(true);
    expect(readsFiles('import { x } from "./fsUtils";')).toBe(false);
  });
});
