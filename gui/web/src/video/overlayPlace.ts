import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import type { ProjectView } from "../types/project";
import { followedSpan } from "../utils/followedTimes";
import { toastCopy } from "../utils/toastCatalog";

/**
 * Where an overlay goes once its file is copied. That can take minutes, and someone can cut
 * earlier in the show meanwhile, so it goes to the words that its times were at in *before*.
 */
export async function placeAfterCopy(
  projectPath: string,
  before: ProjectView | null,
  { startSec, endSec }: { readonly startSec: number; readonly endSec: number },
  signal: AbortSignal,
): Promise<{ readonly startSec: number; readonly endSec: number }> {
  // The newest cut can still be on its way here. Without an answer, the show on screen counts.
  await refreshDocumentProject(projectPath).catch(() => undefined);
  signal.throwIfAborted();
  const at = followedSpan(before, useDawStore.getState().projectEditBasis(), {
    start: startSec,
    end: endSec,
  });
  if (!at) throw new Error(toastCopy("overlay.timeCut"));
  return { startSec: at.start, endSec: at.end };
}
