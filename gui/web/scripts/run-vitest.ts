import { execFileSync, spawnSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative, resolve } from "node:path";
import {
  readsFiles,
  selectVitest,
  type VitestSelection,
} from "./vitestSelection.ts";

const web = resolve(import.meta.dirname, "..");
const root = resolve(web, "../..");

function git(...args: string[]): string {
  return execFileSync("git", ["-C", root, ...args], {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
}

/**
 * A pull request run checks out the merge commit at depth 1. Its first parent
 * is the base branch tip, which has to be fetched before the two can be diffed.
 */
function changedFiles(): string[] {
  const commit = git("cat-file", "-p", "HEAD").split("\n\n")[0] ?? "";
  const parents = [...commit.matchAll(/^parent ([0-9a-f]+)$/gm)];
  const base = parents[0]?.[1];
  if (parents.length !== 2 || !base) {
    throw new Error("HEAD is not a merge commit");
  }
  git("fetch", "--no-tags", "--depth=1", "origin", base);
  return git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
    .split("\0")
    .filter(Boolean);
}

function fileReaders(): string[] {
  return ["src", "e2e"].flatMap((dir) =>
    readdirSync(join(web, dir), { recursive: true, encoding: "utf8" })
      .filter((name) => /\.tsx?$/.test(name))
      .map((name) => join(web, dir, name))
      .filter((path) => readsFiles(readFileSync(path, "utf8")))
      .map((path) => relative(root, path)),
  );
}

function readJson(path: string) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function select(): VitestSelection {
  try {
    const { GITHUB_EVENT_NAME: name, GITHUB_EVENT_PATH: path } = process.env;
    return selectVitest(
      name,
      name === "pull_request" && path ? readJson(path) : undefined,
      readJson(join(root, "config/branches.json")).base,
      changedFiles,
      fileReaders,
    );
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return { full: true, why: message.split("\n")[0] ?? message };
  }
}

const selection = select();
const command = selection.full
  ? ["run"]
  : [
      "related",
      "--run",
      // `related` turns this on, which would pass a file with no tests in it.
      "--passWithNoTests=false",
      ...selection.files.map((file) => join(root, file)),
    ];
console.log(
  `Vitest: ${selection.full ? "all tests" : "related tests"} (${selection.why})`,
);
const vitest = join(
  dirname(createRequire(import.meta.url).resolve("vitest/package.json")),
  "vitest.mjs",
);
const result = spawnSync(
  process.execPath,
  [vitest, ...command, ...process.argv.slice(2)],
  { stdio: "inherit" },
);
if (result.error) console.error(result.error.message);
process.exitCode = result.status ?? 1;
