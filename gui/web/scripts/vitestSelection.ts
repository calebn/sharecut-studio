/**
 * Which Vitest files `npm test` runs. A pull request into the base branch runs
 * the files its diff reaches; every other run, and every doubt, runs them all.
 */

/** The parts of a GitHub `pull_request` event payload this reads. */
export interface PullRequestEvent {
  pull_request?: { base?: { ref?: string }; head?: { ref?: string } };
}

export type VitestSelection =
  { full: true; why: string } | { full: false; why: string; files: string[] };

/** `src/test/setup.ts` reads the stylesheet at run time, so no import leads to it. */
const RERUNS_ALL = new Set([
  ".github/workflows/test.yml",
  "gui/web/src/test/setup.ts",
  "gui/web/src/styles/partials/system-player-ab.css",
]);

/** Under gui/web only these folders are followed by the import graph. */
const GRAPH_DIRS = ["gui/web/src/", "gui/web/e2e/"];

const FILE_ACCESS =
  /(?:\bfrom|\bimport|\brequire\()\s*\(?\s*["'](?:node:)?(?:fs|fs\/promises|child_process)["']/;

/** A module that can read a file the import graph does not show. */
export function readsFiles(source: string): boolean {
  return FILE_ACCESS.test(source);
}

/** `changed` and `fileReaders` are repository paths, read only when needed. */
export function selectVitest(
  eventName: string | undefined,
  event: PullRequestEvent | undefined,
  baseBranch: string,
  changed: () => string[],
  fileReaders: () => string[],
): VitestSelection {
  const full = (why: string): VitestSelection => ({ full: true, why });
  if (eventName !== "pull_request") return full("not a pull request");
  const base = event?.pull_request?.base?.ref;
  const head = event?.pull_request?.head?.ref;
  if (!base || !head) return full("the event names no base and head branch");
  if (base !== baseBranch) return full(`the pull request targets ${base}`);
  if (head.startsWith("release-please")) return full("release pull request");

  const files = changed();
  const trigger = files.find(
    (file) =>
      RERUNS_ALL.has(file) ||
      (file.startsWith("gui/web/") &&
        !GRAPH_DIRS.some((dir) => file.startsWith(dir))),
  );
  if (trigger) return full(`${trigger} changed`);
  const readers = fileReaders().filter((file) => !RERUNS_ALL.has(file));
  return {
    full: false,
    why: `${files.length} changed and ${readers.length} file-reading modules`,
    files: [...new Set([...files, ...readers])],
  };
}
