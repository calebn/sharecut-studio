import { create } from "zustand";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import type { VideoArrival } from "./directVideo/arrivals";
import {
  dismissGoneGuestKey,
  EMPTY_GONE_GUESTS,
  type GoneGuestState,
  reconcileGoneGuests,
} from "./goneGuestNotices";
import {
  type HostVideoState,
  type HostVideoWriter,
  NO_HOST_VIDEO,
} from "./hostVideoWriter";
import type { TakeClipping } from "./keeper/clipRegions";
import type { PressureReason } from "./keeper/pressureLadder";
import { received } from "./keeper/receipt";
import type { ByteSink } from "./keeper/store";
import type { CantHearReason } from "./monitor/e2eeBus";
import { startPromptFor } from "./startPrompt";
import type { InboxItem } from "./types";
import {
  type CaptureHealth,
  type RecordSessionSummary,
  type RecordSnapshot,
  shouldApplyRecordSnapshot,
} from "./types";

/** The countdown this tab announced and will end with a Start. Another tab or a reload holds none. */
export type HostPreRoll = {
  round: number;
  sessionId: string;
  /** `performance.now()` at which the Start is due. */
  dueAtMs: number;
  /** `performance.now()` when the countdown opened here; a tap right after it is a double-click, not a skip. */
  armedAtMs: number;
};

/** The host's camera, live or recorded (#6042). */
export type HostCamera = {
  readonly on: boolean;
  /** It was on and went away by itself: unplugged, or its permission taken back. */
  readonly lost: boolean;
  /** This page had trouble recording it. */
  readonly faulty: boolean;
  /** Why this computer ended its video in the open take; it goes on in the next one. */
  readonly overloaded: PressureReason | null;
};

export const NO_HOST_CAMERA: HostCamera = {
  on: false,
  lost: false,
  faulty: false,
  overloaded: null,
};

type RecordHostState = {
  /** Kept here, not in a component, so a Stage switch or an unmount never loses the Start. */
  preRoll: HostPreRoll | null;
  setPreRoll: (preRoll: HostPreRoll | null) => void;
  startPromptOpen: boolean;
  setStartPromptOpen: (open: boolean) => void;
  snapshot: RecordSnapshot | null;
  receivedAtMs: number | null;
  connected: boolean;
  /** The server could not attach this host to the room, so no snapshot does not mean no room. */
  recordAttachFailed: boolean;
  /** The server has said something on the record plane for this socket, so an empty snapshot is a real "no room". */
  recordSettled: boolean;
  settleRecord: () => void;
  setRecordAttachFailed: (failed: boolean) => void;
  /** The record socket was open and has since closed (a drop, not the first connect). */
  dropped: boolean;
  startPending: boolean;
  /** Last failed host record command (transport or land); shown on the Record stage. */
  transportError: string | null;
  setTransportError: (error: string | null) => void;
  keeperSink: ByteSink | null;
  keeperStorageError: string | null;
  captureHealth: CaptureHealth;
  /** The host mic is open: set by `useHostKeeperCapture` from the same `micLive` it opens the stream with. */
  micLive: boolean;
  setMicLive: (live: boolean) => void;
  /** The host is recorded, but their mic is blocked, missing, lost or still asking: a take would hold nothing of theirs. */
  micMissing: boolean;
  setMicMissing: (missing: boolean) => void;
  /** Each remote guest's level, 0 to 1, from the host monitor. */
  peerLevels: Record<string, number>;
  setPeerLevels: (levels: Record<string, number>) => void;
  /** Guests whose link is out of date (its keys are for another copy of the room), so they can't hear it (#6557). */
  peerStaleLinks: readonly string[];
  setPeerStaleLinks: (ids: readonly string[]) => void;
  /** People whose page says it can't hear the room, and why, by participant id (#6557). */
  peerCantHear: Readonly<Record<string, CantHearReason>>;
  setPeerCantHear: (marks: Readonly<Record<string, CantHearReason>>) => void;
  /** Guests whose camera video is coming straight to this page, or stopped on its way (#6041). */
  videoArrivals: readonly VideoArrival[];
  setVideoArrivals: (arrivals: readonly VideoArrival[]) => void;
  /** Where the Record stage shows the host's camera panel; null while another stage is open (#6042). */
  liveVideoSlot: HTMLElement | null;
  setLiveVideoSlot: (slot: HTMLElement | null) => void;
  /** Who speaks, by participant id, while the Record stage is open. */
  speakingIds: readonly string[];
  setSpeakingIds: (ids: readonly string[]) => void;
  hostCamera: HostCamera;
  setHostCamera: (camera: HostCamera) => void;
  /** How writing the host's own camera into the project goes (#6042). */
  hostVideo: HostVideoState;
  /**
   * The writers with video that only this page has. One outlives its room: what
   * is left when the room ends still goes into the project.
   */
  unsavedHostVideo: ReadonlySet<HostVideoWriter>;
  setHostVideoUnsaved: (writer: HostVideoWriter, unsaved: boolean) => void;
  takeClipping: TakeClipping | null;
  setTakeClipping: (clipping: TakeClipping | null) => void;
  setCaptureHealth: (health: CaptureHealth) => void;
  setKeeperStorage: (sink: ByteSink | null, error: string | null) => void;
  /** A late websocket snapshot for an ended room must not re-apply it. */
  endedSessionId: string | null;
  /** The Record stage's End room is stopping, saving or revoking: no other door may end the room. */
  endingRoom: boolean;
  setEndingRoom: (ending: boolean) => void;
  setSnapshot: (snap: RecordSnapshot | null) => void;
  markEnded: (sessionId: string) => void;
  liftEnded: (sessionId: string) => void;
  setConnected: (connected: boolean) => void;
  /** The socket was torn down on purpose (project switch, disable): not a drop. */
  resetConnection: () => void;
  beginStart: () => void;
  finishStartRisk: (verified: boolean) => void;
  /** Notices for recorded guests whose tiles became Invite slots (declined or left pre-take). */
  goneGuests: GoneGuestState;
  dismissGoneGuest: (key: string) => void;
  /** Host-wide record sessions snapshot published by `useHostRecordRecovery`. */
  recoverySessions: readonly RecordSessionSummary[];
  recoverySessionsProject: string | null;
  /** The same read's stored items with no listed person, and when the inbox was last checked. */
  recoveryInboxOther: readonly InboxItem[];
  recoveryInboxCheckedAt: string | null;
  /** The feed's time, which the lines and the badge are told at. */
  recoveryNow: number;
  recoveryFeedActive: boolean;
  recoveryRefreshTick: number;
  setRecoverySessions: (
    projectPath: string | null,
    sessions: readonly RecordSessionSummary[],
    now: number,
    inboxOther?: readonly InboxItem[],
    inboxCheckedAt?: string | null,
  ) => void;
  setRecoveryFeedActive: (active: boolean) => void;
  bumpRecoveryRefresh: () => void;
  /** Sessions where the host stopped a removed guest here: their card stays, to say so. */
  stoppedSessionIds: ReadonlySet<string>;
  keepStoppedSession: (sessionId: string) => void;
};

export const NO_RECORD_ROOM_REASON = "Create a record room first.";

export type RecordRoomStatus = "open" | "none" | "unknown";

/** "none" is a positive signal: the server answered the attach pass on this socket with a room, a no-room frame or a failure. Silence is "unknown". */
export function recordRoomStatus(
  s: Pick<
    RecordHostState,
    "snapshot" | "connected" | "recordAttachFailed" | "recordSettled"
  >,
): RecordRoomStatus {
  if (s.snapshot) return "open";
  return s.connected && s.recordSettled && !s.recordAttachFailed
    ? "none"
    : "unknown";
}

export function isHostRecordBusy(state: RecordHostState): boolean {
  return (
    state.startPending ||
    state.preRoll !== null ||
    state.endingRoom ||
    state.snapshot?.state === "recording" ||
    state.snapshot?.state === "paused"
  );
}

export function isHostRecordBusyNow(): boolean {
  return isHostRecordBusy(useRecordHostStore.getState());
}

const clearViewport = () => {
  timelineViewportRegistry.setVisualPan(null);
  timelineViewportRegistry.setLayoutProjection(null);
};

export const useRecordHostStore = create<RecordHostState>((set) => ({
  preRoll: null,
  setPreRoll: (preRoll) => set({ preRoll }),
  startPromptOpen: false,
  setStartPromptOpen: (startPromptOpen) => set({ startPromptOpen }),
  snapshot: null,
  receivedAtMs: null,
  connected: false,
  recordAttachFailed: false,
  recordSettled: false,
  settleRecord: () => set({ recordSettled: true }),
  setRecordAttachFailed: (recordAttachFailed) => set({ recordAttachFailed }),
  dropped: false,
  startPending: false,
  transportError: null,
  setTransportError: (transportError) => set({ transportError }),
  keeperSink: null,
  keeperStorageError: null,
  captureHealth: null,
  micLive: false,
  setMicLive: (micLive) => set({ micLive }),
  micMissing: false,
  setMicMissing: (micMissing) => set({ micMissing }),
  peerLevels: {},
  setPeerLevels: (peerLevels) => set({ peerLevels }),
  peerStaleLinks: [],
  setPeerStaleLinks: (peerStaleLinks) => set({ peerStaleLinks }),
  peerCantHear: {},
  setPeerCantHear: (peerCantHear) => set({ peerCantHear }),
  videoArrivals: [],
  setVideoArrivals: (videoArrivals) => set({ videoArrivals }),
  liveVideoSlot: null,
  setLiveVideoSlot: (liveVideoSlot) => set({ liveVideoSlot }),
  speakingIds: [],
  setSpeakingIds: (speakingIds) => set({ speakingIds }),
  hostCamera: NO_HOST_CAMERA,
  setHostCamera: (hostCamera) => set({ hostCamera }),
  hostVideo: NO_HOST_VIDEO,
  unsavedHostVideo: new Set(),
  setHostVideoUnsaved: (writer, unsaved) =>
    set(({ unsavedHostVideo }) => {
      if (unsavedHostVideo.has(writer) === unsaved) return {};
      const next = new Set(unsavedHostVideo);
      if (unsaved) next.add(writer);
      else next.delete(writer);
      return { unsavedHostVideo: next };
    }),
  takeClipping: null,
  setTakeClipping: (takeClipping) => set({ takeClipping }),
  setCaptureHealth: (captureHealth) => set({ captureHealth }),
  setKeeperStorage: (keeperSink, keeperStorageError) =>
    set({ keeperSink, keeperStorageError }),
  endedSessionId: null,
  endingRoom: false,
  setEndingRoom: (endingRoom) => set({ endingRoom }),
  markEnded: (sessionId) =>
    set((state) => {
      const recoveryRefreshTick = state.recoveryRefreshTick + 1;
      if (state.snapshot?.session_id === sessionId) {
        clearViewport();
        return {
          endedSessionId: sessionId,
          snapshot: null,
          receivedAtMs: null,
          preRoll: null,
          startPromptOpen: false,
          goneGuests: EMPTY_GONE_GUESTS,
          recoveryRefreshTick,
        };
      }
      return { endedSessionId: sessionId, recoveryRefreshTick };
    }),
  liftEnded: (sessionId) =>
    set((state) =>
      state.endedSessionId === sessionId
        ? {
            endedSessionId: null,
            recordSettled: false,
            recoveryRefreshTick: state.recoveryRefreshTick + 1,
          }
        : state,
    ),
  setSnapshot: (snapshot) =>
    set((state) => {
      if (snapshot && snapshot.session_id === state.endedSessionId) {
        return state;
      }
      if (snapshot) received(snapshot);
      const cleared =
        snapshot && state.endedSessionId !== null
          ? { endedSessionId: null }
          : null;
      if (
        snapshot &&
        state.snapshot?.session_id === snapshot.session_id &&
        (!shouldApplyRecordSnapshot(snapshot, state.snapshot) ||
          (snapshot.server_time_ns != null &&
            snapshot.server_time_ns === state.snapshot.server_time_ns))
      )
        return cleared ?? state;
      if (
        (state.snapshot?.state === "recording" ||
          state.snapshot?.state === "paused") &&
        (!snapshot ||
          (snapshot.state !== "recording" && snapshot.state !== "paused") ||
          snapshot.session_id !== state.snapshot.session_id ||
          snapshot.take_index !== state.snapshot.take_index)
      ) {
        clearViewport();
      }
      // The room ended, was replaced, or left the lobby: the countdown this tab held is over.
      const keepPreRoll =
        snapshot &&
        state.preRoll &&
        snapshot.state === "lobby" &&
        snapshot.session_id === state.preRoll.sessionId;
      const keepStartPrompt =
        state.startPromptOpen &&
        snapshot !== null &&
        snapshot.session_id === state.snapshot?.session_id &&
        (snapshot.state === "lobby" || snapshot.state === "stopped") &&
        startPromptFor(snapshot) !== null;
      const takeBegan =
        snapshot?.state === "recording" &&
        state.snapshot !== null &&
        snapshot.session_id === state.snapshot.session_id &&
        snapshot.take_index !== state.snapshot.take_index;
      return {
        ...cleared,
        ...(snapshot
          ? { recordAttachFailed: false, recordSettled: true }
          : null),
        ...(takeBegan ? { transportError: null } : null),
        snapshot,
        receivedAtMs: snapshot ? performance.now() : null,
        preRoll: keepPreRoll ? state.preRoll : null,
        startPromptOpen: keepStartPrompt,
        goneGuests: reconcileGoneGuests(state.goneGuests, snapshot),
      };
    }),
  setConnected: (connected) =>
    set((state) => ({
      connected,
      recordSettled: false,
      ...(connected ? { recordAttachFailed: false } : null),
      dropped: connected ? false : state.connected || state.dropped,
    })),
  resetConnection: () =>
    set({
      connected: false,
      dropped: false,
      recordAttachFailed: false,
      recordSettled: false,
      goneGuests: EMPTY_GONE_GUESTS,
    }),
  goneGuests: EMPTY_GONE_GUESTS,
  dismissGoneGuest: (key) =>
    set((state) => ({
      goneGuests: dismissGoneGuestKey(state.goneGuests, key),
    })),
  beginStart: () => set({ startPending: true }),
  finishStartRisk: (verified) =>
    set((state) => ({
      startPending: verified ? false : state.startPending,
    })),
  recoverySessions: [],
  recoverySessionsProject: null,
  recoveryInboxOther: [],
  recoveryInboxCheckedAt: null,
  recoveryNow: 0,
  recoveryFeedActive: false,
  recoveryRefreshTick: 0,
  setRecoverySessions: (
    recoverySessionsProject,
    recoverySessions,
    recoveryNow,
    recoveryInboxOther = [],
    recoveryInboxCheckedAt = null,
  ) =>
    set({
      recoverySessionsProject,
      recoverySessions,
      recoveryNow,
      recoveryInboxOther,
      recoveryInboxCheckedAt,
    }),
  setRecoveryFeedActive: (recoveryFeedActive) => set({ recoveryFeedActive }),
  bumpRecoveryRefresh: () =>
    set((state) => ({ recoveryRefreshTick: state.recoveryRefreshTick + 1 })),
  stoppedSessionIds: new Set(),
  keepStoppedSession: (sessionId) =>
    set((state) => ({
      stoppedSessionIds: new Set(state.stoppedSessionIds).add(sessionId),
    })),
}));
