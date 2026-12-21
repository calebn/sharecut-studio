import type { StateCreator } from "zustand";
import type {
  ProgramGridLayout,
  ProgramSwitchState,
} from "../video/programSwitchState";
import type { DawStore } from "./types";

type LivePin = NonNullable<ProgramSwitchState["activeLivePin"]>;

export const NO_SHOT_IN_FLIGHT = "none";

export type StudioIntent = Readonly<{
  tab: "reframe" | "overlays" | "program";
  shotId: string;
  cameraId: string | null;
}>;

export type ProgramSession = Readonly<{
  hostPath: string;
  livePin: LivePin | null;
  previewIndex: number | null;
  gridLayout: ProgramGridLayout | null;
  reviewShotId: string | null;
  reviewRoster: readonly string[];
  inFlightShotId: string | null;
  studioOpen: boolean;
  studioIntent: StudioIntent | null;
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
    inFlightShotId: null,
    studioOpen: false,
    studioIntent: null,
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
