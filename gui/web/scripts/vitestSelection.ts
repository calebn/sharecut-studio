export interface PullRequestEvent {
  pull_request?: { base?: { ref?: string }; head?: { ref?: string } };
}

export type VitestSelection =
  { full: true; why: string } | { full: false; why: string; files: string[] };

const SETUP = "gui/web/src/test/setup.ts";
const STYLESHEET_SETUP_READS =
  "gui/web/src/styles/partials/system-player-ab.css";

const RERUNS_ALL = new Set([
  ".github/workflows/test.yml",
  SETUP,
  STYLESHEET_SETUP_READS,
]);

const GRAPH_DIRS = ["gui/web/src/", "gui/web/e2e/"];

/** `vitest related` does not link a `?raw` glob to the files it matches. */
const RAW_GLOB = /\bquery:\s*["']\?raw["']/;

const FILE_ACCESS =
  /(?:\bfrom|\bimport|\brequire\()\s*\(?\s*["'](?:node:)?(?:fs|fs\/promises|child_process)["']/;

export function readsFiles(source: string): boolean {
  return FILE_ACCESS.test(source) || RAW_GLOB.test(source);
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
