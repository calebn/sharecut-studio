import { mergeSpeakerLaneCommand, replyHistoryHead } from "../api";
import { canManageProjects } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { TrackView } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { mergeTargetLanes, splitSpeakersBlocker } from "../utils/speakerSplit";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { enqueueTrackMutate } from "./trackMutation";
import type { ExecuteResult } from "./types";

const MERGE_HOST_ONLY = "Only the host can merge speaker tracks";
const MERGE_PICK = "Choose two tracks of the same speaker split";

const speakerName = (track: TrackView): string =>
  track.speaker?.trim() || track.label || track.id;

/** Both tracks as they are now, or why they can't be merged. */
function lanesToMerge(
  args: Record<string, unknown>,
): { from: TrackView; into: TrackView } | string {
  const { project, projectPath } = useDawStore.getState();
  if (!canManageProjects(projectPath)) return MERGE_HOST_ONLY;
  const tracks = project?.tracks ?? [];
  const from = tracks.find((track) => track.id === args.trackId);
  const into =
    from &&
    mergeTargetLanes(tracks, from.id).find(
      (track) => track.id === args.intoTrackId,
    );
  return from && into ? { from, into } : MERGE_PICK;
}

async function mergeLanes(
  args: Record<string, unknown>,
): Promise<ExecuteResult> {
  const { projectPath: asked } = useDawStore.getState();
  return enqueueTrackMutate(async () => {
    const { projectPath } = useDawStore.getState();
    const lanes = projectPath === asked ? lanesToMerge(args) : MERGE_PICK;
    if (typeof lanes === "string" || !projectPath) {
      const reason = typeof lanes === "string" ? lanes : MERGE_PICK;
      return { status: "disabled", reason };
    }
    const { from, into } = lanes;
    try {
      const reply = await mergeSpeakerLaneCommand(
        projectPath,
        from.id,
        into.id,
      );
      const after = useDawStore.getState();
      after.announceStatus(
        toastCopy("speaker.merged", speakerName(from), speakerName(into)),
        { undo: replyHistoryHead(reply) },
      );
      after.setSelection(null, null);
      return { status: "ok" };
    } catch (error) {
      const reason = errorMessage(error);
      useDawStore
        .getState()
        .announceStatus(toastCopy("action.failed", "Merge", reason), {
          tone: "error",
        });
      return { status: "disabled", reason, told: true };
    }
  });
}

/** Opens Prepare at the track's split prompt; the card starts the job and owns its undo. */
export function registerSpeakerSplitCommands(): void {
  registerCommand("track.mergeLane", mergeLanes);

  registerCommand("track.splitSpeakers", (args) => {
    const s = useDawStore.getState();
    const trackId =
      typeof args.trackId === "string" && args.trackId
        ? args.trackId
        : s.selection?.kind === "track"
          ? s.selection.trackId
          : null;
    const track = s.project?.tracks.find(
      (candidate) => candidate.id === trackId,
    );
    const blocker = splitSpeakersBlocker(
      track,
      canManageProjects(s.projectPath),
    );
    if (blocker || trackId == null) {
      return {
        status: "disabled",
        reason: blocker ?? "Select a track to split",
      };
    }
    s.setPrepareFocusTrackId(trackId);
    s.openStage("prepare");
    return { status: "ok" };
  });
}
