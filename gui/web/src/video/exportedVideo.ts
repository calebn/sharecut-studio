import { bounceResultAction } from "../services/bounceResultAction";
import { hostFileAccess } from "../services/hostFileAccess";
import type { ToastAction } from "../state/types";

const EXPORT_FOLDER = "export/";

/** `episode.mp4` of `export/episode.mp4`. */
export const exportedName = (relpath: string): string =>
  relpath.split("/").at(-1) ?? relpath;

/** How to get to finished files: shown in their folder in the app, downloaded in a browser. */
export function exportedVideoAction(
  projectPath: string,
  ...relpaths: readonly string[]
): ToastAction | undefined {
  if (!relpaths.every((path) => path.startsWith(EXPORT_FOLDER))) {
    return undefined;
  }
  const access = hostFileAccess();
  const action = bounceResultAction(
    projectPath,
    relpaths.map((path) => path.slice(EXPORT_FOLDER.length)),
    access,
  );
  return access === "reveal" && action
    ? { ...action, label: "Show in folder" }
    : action;
}
