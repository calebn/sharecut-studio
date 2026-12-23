import { useShallow } from "zustand/react/shallow";
import { reviewPictureTurnedOff } from "../hooks/useReviewPicture";
import { useModels } from "../models";
import { withSessionTokenQuery } from "../sessionAuth";
import { isGuestSession, reviewApiBase, shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useGuestReviewPictureSeed } from "../state/reviewPictureSync";
import type { ProjectView } from "../types/project";
import { isDeliverListenShare } from "../video/mapReviewShareToPicture";

const loadedAt = new WeakMap<ProjectView, number>();

/** Another address after each change to the show, so a comment never keeps the old picture. */
function loadStamp(project: ProjectView): number {
  const at = loadedAt.get(project) ?? Date.now();
  loadedAt.set(project, at);
  return at;
}

/**
 * The address of a small picture of what the show has on screen at a second, for a comment there.
 * Undefined when this session has no picture: video off, no cameras, a link without them, or a guest who
 * turned the picture off.
 */
export function useCommentPicture(): (atSec: number) => string | undefined {
  const modelsVideo = useModels().video;
  const {
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    shareVideoEnabled,
  } = useDawStore(
    useShallow((s) => ({
      shareVideoEnabled: s.shareVideoEnabled,
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
    })),
  );
  const seed = useGuestReviewPictureSeed(projectPath);
  return (atSec) => {
    if (!modelsVideo && !shareVideoEnabled) return undefined;
    if (!project || !Number.isFinite(atSec) || atSec < 0) return undefined;
    const query = `at_sec=${atSec}&v=${loadStamp(project)}`;
    if (!isGuestSession(projectPath, guestMode)) {
      return (project.video?.cameras.length ?? 0) > 0
        ? withSessionTokenQuery(
            `/api/video/frame?path=${encodeURIComponent(projectPath)}&${query}`,
          )
        : undefined;
    }
    const token = shareTokenFromKey(projectPath);
    const picture = project.review_picture ?? seed;
    if (
      !token ||
      !picture?.manifest ||
      picture.enabled === false ||
      isDeliverListenShare(
        guestMode,
        shareCapabilities,
        picture.deliver_listen,
      ) ||
      reviewPictureTurnedOff(token)
    )
      return undefined;
    return `${reviewApiBase(token)}/frame?${query}`;
  };
}
