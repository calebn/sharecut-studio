import type { StateCreator } from "zustand";
import type {
  VideoCameraPrepareResponse,
  VideoManifestResponse,
} from "../types/api.generated";
import type { ProgramGridLayout, ProgramLivePin } from "../types/programSwitch";
import type { DawStore } from "./types";

/** Stands for a command that names no single shot. */
export const NO_SHOT_IN_FLIGHT = "none";

export type StudioIntent = Readonly<{
  tab: "cameras" | "reframe" | "overlays" | "program";
  /** The shot to work on, or null to leave it as it was. */
  shotId: string | null;
  cameraId: string | null;
}>;

/** What there is of a camera file, and how far its previews were when that was read. */
export type FileManifestRead = Readonly<{
  manifest: VideoManifestResponse;
  built: number | null;
}>;

export type ProgramSession = Readonly<{
  hostPath: string;
  livePin: ProgramLivePin | null;
  previewIndex: number | null;
  gridLayout: ProgramGridLayout | null;
  reviewShotId: string | null;
  reviewRoster: readonly string[];
  /** The shot pressed on the timeline: it stays selected while Edit shows it. */
  timelineShotId: string | null;
  /** One entry per command still being sent. */
  inFlightShotIds: readonly string[];
  studioOpen: boolean;
  /** Edit draws the picture above the Script now. */
  editPictureShown: boolean;
  studioIntent: StudioIntent | null;
  /** The host's last answer on the previews it builds, one row per camera file. */
  previewBuild: readonly VideoCameraPrepareResponse[];
  /** Goes up when someone asks where the show uses each camera again. */
  timelineReloads: number;
  /** The camera files whose filmstrips someone drew, by their fingerprint. */
  fileManifests: Readonly<Record<string, FileManifestRead>>;
}>;

export interface ProgramSessionSliceState {
  programSession: ProgramSession | null;
  setProgramSession: (session: ProgramSession | null) => void;
  patchProgramSession: (
    patch: Partial<Omit<ProgramSession, "hostPath">>,
  ) => void;
}

export function emptyProgramSession(hostPath: string): ProgramSession {
  return {
    hostPath,
    livePin: null,
    previewIndex: null,
    gridLayout: null,
    reviewShotId: null,
    reviewRoster: [],
    timelineShotId: null,
    inFlightShotIds: [],
    studioOpen: false,
    editPictureShown: false,
    studioIntent: null,
    previewBuild: [],
    timelineReloads: 0,
    fileManifests: {},
  };
}

export const createProgramSessionSlice: StateCreator<
  DawStore,
  [],
  [],
  ProgramSessionSliceState
> = (set) => ({
  programSession: null,
  setProgramSession: (programSession) => set({ programSession }),
  patchProgramSession: (patch) =>
    set((s) =>
      s.programSession === null
        ? s
        : { programSession: { ...s.programSession, ...patch } },
    ),
});
