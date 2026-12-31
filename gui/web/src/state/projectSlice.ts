import type { StateCreator } from "zustand";
import { resetDocumentAuthority } from "../document/authorityState";
import { isFrozenReviewKey, onFrozenReviewChange } from "../frozenReview";
import { resetServerClock } from "../presence/clock";
import { isShareProjectKey } from "../shareMode";
import { TIME_EPS_SEC } from "../types/limits.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { ProjectView } from "../types/project";
import { isTerminalJobStatus, withItemRuns } from "../utils/pipeline";
import { anchoredPlayheadAfterProject } from "../utils/playheadAnchor";
import { toastCopy } from "../utils/toastCatalog";
import { waveformViewState } from "../utils/waveformViewPref";
import { sessionSecOf } from "../utils/zoom";
import { afterCutAfterProject } from "./afterCutSlice";
import { endAgentAuditionPatch } from "./agentAudition";
import {
  historyPreviewProjectInitial,
  previewProjectPatch,
} from "./historyPreviewSlice";
import { mixRefreshProjectInitial } from "./mixRefreshSlice";
import {
  effectiveChosen,
  onProxyPitchStretchAvailabilityChange,
  playbackSpeedAvailable,
  sameProjectRatePatch,
} from "./playbackSpeed";
import { presenceProjectInitial } from "./presenceSlice";
import {
  appliedMuteFollowPatch,
  chapterFollowPatch,
  clipFollowPatch,
  NO_SELECTION,
  transcriptSelectionFollowPatch,
} from "./selectionSlice";
import { shotFollowPatch } from "./shotFollow";
import { soloFollowPatch } from "./soloFollow";
import { stageProjectInitial } from "./stageSlice";
import { fitZoomPatch, zoomReclampPatch } from "./storeMath";
import { timelineViewportRegistry } from "./timelineViewportRegistry";
import { transportProjectInitial } from "./transportSlice";
import type { DawStore } from "./types";
import { chromeInitial, uiAlwaysInitial, uiProjectInitial } from "./uiSlice";

export interface RunsSliceState {
  debleedJob: PipelineJobSnapshot | null;
  setDebleedJob: (job: PipelineJobSnapshot | null) => void;
  /** The latest run of each approved item, for its Review card. */
  itemRuns: ReadonlyMap<string, PipelineJobSnapshot>;
  noteItemRuns: (jobs: readonly PipelineJobSnapshot[]) => void;
  /** The project's last video export of the episode that made a file, for the Export tab. */
  finishedVideoExport: PipelineJobSnapshot | null;
  /** The same for one clip or all approved ones. */
  finishedClipExport: PipelineJobSnapshot | null;
  /** `jobs` is a status read's list, newest first. */
  noteVideoExports: (jobs: readonly PipelineJobSnapshot[]) => void;
}

const isClipExport = ({ result }: PipelineJobSnapshot): boolean =>
  !!result && ("clips" in result || "clip_id" in result);

type ProjectSlice = Pick<
  DawStore,
  | "project"
  | "projectPath"
  | "projectEpoch"
  | "guestMode"
  | "shareCapabilities"
  | "shareTranscriptWords"
  | "shareVideoEnabled"
  | "shareAuthor"
  | "frozenReview"
  | "reviewPeaks"
  | "setReviewPeaks"
  | "projectEditBasis"
  | "setProject"
  | "setGuestMode"
  | "setPipelineJob"
  | "pipelineJob"
  | "setupWaitingProject"
  | "setActivityJob"
  | "activityJob"
  | "setVideoJob"
  | "debleedJob"
  | "setDebleedJob"
  | "itemRuns"
  | "noteItemRuns"
  | "finishedVideoExport"
  | "finishedClipExport"
  | "noteVideoExports"
  | "videoJob"
  | "setActivityRunningCount"
  | "activityRunningCount"
  | "hydrate"
>;

// Whether speed was available at the last hydrate, so a same-path refresh can tell the frozen status flipped.
let hydratedAvailable: boolean | null = null;

// The one rule for a flip: hydrate (same path) and a frozen-status change with no hydrate (confirmDeadLink -> loadReviewBootstrap) both take the patch here.
function takeAvailabilityFlipPatch(
  s: Parameters<typeof sameProjectRatePatch>[0],
  projectPath: string,
) {
  const was = hydratedAvailable;
  hydratedAvailable = playbackSpeedAvailable(projectPath);
  return sameProjectRatePatch(s, projectPath, was);
}

const PASSAGE_END_SEC = 0.002;

/**
 * Keeps a listener at the same words when an edit moves them: the play position, where the
 * passage being played ends, and where Stop goes back to.
 */
function followPlayback(
  state: Pick<
    DawStore,
    | "project"
    | "isPlaying"
    | "sourcePreview"
    | "playheadSec"
    | "playheadSeekRevision"
    | "playUntilSec"
    | "playStartSec"
  >,
  nextProject: ProjectView | null,
): { patch: Partial<DawStore>; truncatedToEnd: boolean } {
  const follow = (sec: number) =>
    anchoredPlayheadAfterProject(state.project, nextProject, sec) ?? sec;
  const playheadSec = follow(state.playheadSec);
  const patch: Partial<DawStore> = {};
  if (state.playUntilSec !== null) {
    // Followed from just inside the passage: at a join the end itself is the next clip's.
    const end = follow(state.playUntilSec - PASSAGE_END_SEC) + PASSAGE_END_SEC;
    patch.playUntilSec = Math.max(playheadSec, end);
  }
  if (state.playStartSec !== null)
    patch.playStartSec = follow(state.playStartSec);
  if (playheadSec === state.playheadSec)
    return { patch, truncatedToEnd: false };
  const rawDuration = nextProject?.timeline_duration_sec;
  const nextDuration =
    typeof rawDuration === "number" && Number.isFinite(rawDuration)
      ? Math.max(0, rawDuration)
      : null;
  const truncatedToEnd =
    nextDuration !== null &&
    playheadSec >= nextDuration - TIME_EPS_SEC &&
    state.isPlaying &&
    !state.sourcePreview;
  patch.playheadSec = playheadSec;
  patch.playheadSeekRevision = state.playheadSeekRevision + 1;
  if (truncatedToEnd) patch.isPlaying = false;
  return { patch, truncatedToEnd };
}

const HELD = { patch: {}, truncatedToEnd: false };

export const createProjectSlice: StateCreator<
  DawStore,
  [],
  [],
  ProjectSlice
> = (set, get) => {
  const syncSpeedAvailability = () => {
    const patch = takeAvailabilityFlipPatch(get(), get().projectPath);
    if (Object.keys(patch).length > 0) set(patch);
  };
  onFrozenReviewChange(syncSpeedAvailability);
  onProxyPitchStretchAvailabilityChange(syncSpeedAvailability);
  return {
    project: null,
    projectPath: "",
    projectEpoch: 0,
    guestMode: null as string | null,
    shareCapabilities: null as string[] | null,
    shareTranscriptWords: false,
    shareVideoEnabled: false,
    shareAuthor: null as string | null,
    frozenReview: false,
    reviewPeaks: [] as readonly number[],
    projectEditBasis: () => get().historyPreviewLive ?? get().project,
    setProject: (project) => {
      let truncatedToEnd = false;
      set((state) => {
        if (state.historyPreviewLive !== null) {
          return state.historyPreviewLive === project
            ? state
            : {
                ...previewProjectPatch(state, project),
                ...clipFollowPatch(
                  { ...state, project: state.historyPreviewLive },
                  project,
                ),
                ...soloFollowPatch(state, project),
              };
        }
        if (state.project === project) return state;
        const afterCut = afterCutAfterProject(state, project);
        const followed =
          (isShareProjectKey(state.projectPath) || state.guestMode !== null) &&
          !state.frozenReview &&
          !state.sourcePreview &&
          afterCut === null
            ? followPlayback(state, project)
            : HELD;
        truncatedToEnd = followed.truncatedToEnd;
        return {
          project,
          afterCut,
          ...followed.patch,
          ...chapterFollowPatch(state, project),
          ...clipFollowPatch(state, project),
          ...transcriptSelectionFollowPatch(state, project),
          ...appliedMuteFollowPatch(state, project),
          ...shotFollowPatch(state, project),
          ...soloFollowPatch(state, project),
          ...(fitZoomPatch(state, project) ??
            zoomReclampPatch(state, sessionSecOf({ project }))),
        };
      });
      if (truncatedToEnd) {
        get().announceStatus(toastCopy("playback.pausedEpisodeChanged"));
      }
    },
    setGuestMode: (guestMode: string | null) => set({ guestMode }),
    setReviewPeaks: (reviewPeaks) =>
      set((s) =>
        s.reviewPeaks.length === 0 && reviewPeaks.length === 0
          ? s
          : { reviewPeaks },
      ),
    setPipelineJob: (pipelineJob: PipelineJobSnapshot | null) =>
      set({ pipelineJob }),
    pipelineJob: null,
    setupWaitingProject: null,
    setActivityJob: (activityJob: PipelineJobSnapshot | null) =>
      set({ activityJob }),
    activityJob: null,
    setVideoJob: (videoJob: PipelineJobSnapshot | null) => set({ videoJob }),
    videoJob: null,
    setDebleedJob: (debleedJob: PipelineJobSnapshot | null) =>
      set({ debleedJob }),
    debleedJob: null,
    noteItemRuns: (jobs) =>
      set((s) => {
        const itemRuns = withItemRuns(s.itemRuns, jobs);
        return itemRuns === s.itemRuns ? s : { itemRuns };
      }),
    itemRuns: new Map(),
    noteVideoExports: (jobs) =>
      set((s) => {
        const { finishedVideoExport: episode, finishedClipExport: clip } = s;
        const late = jobs.some(
          ({ id, status }) =>
            (id === episode?.id || id === clip?.id) &&
            !isTerminalJobStatus(status),
        );
        if (late) return s; // read before the export that is kept had ended
        const made = jobs.filter(
          (job) =>
            job.kind === "video_export" &&
            job.project_path === s.projectPath &&
            isTerminalJobStatus(job.status) &&
            job.result,
        );
        const lastEpisode = made.find((job) => !isClipExport(job)) ?? episode;
        const lastClip = made.find(isClipExport) ?? clip;
        return lastEpisode?.id === episode?.id && lastClip?.id === clip?.id
          ? s
          : { finishedVideoExport: lastEpisode, finishedClipExport: lastClip };
      }),
    finishedVideoExport: null,
    finishedClipExport: null,
    setActivityRunningCount: (activityRunningCount: number) =>
      set({ activityRunningCount }),
    activityRunningCount: 0,

    hydrate: (
      projectPath,
      initialProject,
      guestMode = null,
      shareCapabilities = null,
      shareAuthor = null,
      shareTranscriptWords = false,
      shareVideoEnabled = false,
    ) => {
      const prev = get();
      const samePath = prev.projectPath === projectPath;
      const { exportRequested, transcriptFindReplaceOpen } = chromeInitial();
      if (!samePath) {
        timelineViewportRegistry.setVisualPan(null);
        timelineViewportRegistry.setLayoutProjection(null);
        resetDocumentAuthority(projectPath);
        resetServerClock();
      }
      const flipPatch = takeAvailabilityFlipPatch(prev, projectPath);
      const frozenReview = isFrozenReviewKey(projectPath);
      const followed =
        samePath &&
        initialProject !== null &&
        (isShareProjectKey(projectPath) || guestMode !== null) &&
        !frozenReview &&
        !prev.sourcePreview &&
        afterCutAfterProject(prev, initialProject) === null
          ? followPlayback(prev, initialProject)
          : HELD;
      set({
        projectPath,
        projectEpoch: samePath ? prev.projectEpoch : prev.projectEpoch + 1,
        setupWaitingProject: samePath ? prev.setupWaitingProject : null,
        project: initialProject,
        guestMode,
        frozenReview,
        shareCapabilities,
        shareTranscriptWords,
        shareVideoEnabled,
        shareAuthor,
        ...uiAlwaysInitial(),
        // Preserve transport on a same-project shell refresh. A project switch
        // starts a new session and discards the previous project's status (#78).
        ...(samePath
          ? {
              ...flipPatch,
              ...followed.patch,
              ...chapterFollowPatch(prev, initialProject),
              ...clipFollowPatch(
                { ...prev, project: prev.historyPreviewLive ?? prev.project },
                initialProject,
              ),
              ...transcriptSelectionFollowPatch(prev, initialProject),
              ...appliedMuteFollowPatch(prev, initialProject),
              ...shotFollowPatch(prev, initialProject),
              ...soloFollowPatch(prev, initialProject),
              ...previewProjectPatch(prev, initialProject),
            }
          : {
              debleedJob: null,
              itemRuns: new Map(),
              finishedVideoExport: null,
              finishedClipExport: null,
              ...endAgentAuditionPatch(prev),
              ...presenceProjectInitial(),
              playbackRate: effectiveChosen({
                chosenPlaybackRate: prev.chosenPlaybackRate,
                projectPath,
              }),
              ...transportProjectInitial(),
              ...uiProjectInitial(),
              ...mixRefreshProjectInitial(),
              ...historyPreviewProjectInitial(),
              ...stageProjectInitial(guestMode),
              ...NO_SELECTION,
              chrome: {
                ...prev.chrome,
                exportRequested,
                transcriptFindReplaceOpen,
              },
              ...waveformViewState(projectPath),
            }),
        ...zoomReclampPatch(prev, sessionSecOf({ project: initialProject })),
      });
      if (followed.truncatedToEnd) {
        get().announceStatus(toastCopy("playback.pausedEpisodeChanged"));
      }
    },
  };
};
