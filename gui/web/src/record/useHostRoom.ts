import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { hostRecordUploadTransport, loadHostRecordState } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { errorMessage } from "../utils/apiError";
import { sourceIdPointToTimeline } from "../utils/timebase";
import { toastCopy } from "../utils/toastCatalog";
import { type EndUnsavedRead, unsavedOf } from "./endRoom";
import { startBlockerItems, TAKE_CONTROL } from "./hostControls";
import {
  prepareHostKeeperStorage,
  retryHostKeeperStorage,
} from "./hostKeeperStorage";
import { hostRecordsMic } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { submitHostRecordTransport } from "./hostTransport";
import { sendRecordHostCommand } from "./hostWire";
import type { TakeClipRegion } from "./keeper/clipRegions";
import { HOST_COMMENT_QUEUE_TOKEN } from "./liveCommentQueue";
import {
  copyForMicStatus,
  type MicPermissionStatus,
  micGrantFailed,
} from "./micPermission";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import {
  captureAttention,
  discardedTakes,
  findCurrentTake,
  hostReconnectPauseCopyFromSnapshot,
  type RecordSnapshot,
  recordSourceId,
  shouldApplyRecordSnapshot,
} from "./types";
import { useKeeperRecoveryActions } from "./upload/useKeeperRecoveryActions";
import {
  keeperCaptureSettled,
  useHostUploadPoll,
  useRecordUpload,
} from "./upload/useRecordUpload";
import { NO_OUTPUT, type OutputDevice } from "./useOutputDevice";
import { useRecordLiveComments } from "./useRecordLiveComments";
import { useRoomToneCapture } from "./useRoomToneCapture";
import { useRoomToneRound } from "./useRoomToneRound";

export type RecordRoomLookup = "checking" | "none" | "found" | "failed";

type HostLookupRequest = {
  projectPath: string | null;
  hydrate: boolean;
  nonce: number;
  setSnapshot: (snapshot: RecordSnapshot | null) => void;
};

const SHOWN_RESULTS = new Set(["record.createRoom", "record.copyGuestLink"]);
// A refusal with no thrown error would otherwise leave the person guessing.
const SHOWN_REFUSALS = new Set(["record.setTarget"]);

const NO_DEVICES: MediaDeviceInfo[] = [];

const BUSY_REASON = "Another change to the room is still running.";

/** What a host command did, for a caller that must act on it. `busy` marks a call dropped because another was running. */
export type HostCommandOutcome =
  | { status: "ok" }
  | { status: "disabled"; reason: string; busy?: true }
  | { status: "error"; message: string };

/** Read at the moment of asking, not from a render: the store holds the latest snapshot. */
function alreadyStopped(): boolean {
  const state = useRecordHostStore.getState().snapshot?.state;
  return state === "stopped";
}

export type HostRoomCapture = {
  recordingLocally?: boolean;
  keeperFinalizing?: boolean;
  keeperError?: string | null;
  onRetryKeeper?: () => void;
  micError?: string | null;
  micPending?: boolean;
  micStatus?: MicPermissionStatus | null;
  hearing?: boolean;
  monitorError?: string | null;
  stream?: MediaStream | null;
  micLost?: boolean;
  onRetryMic?: () => void;
  onCheckMic?: () => void;
  micCheckFailed?: boolean;
  devices?: MediaDeviceInfo[];
  deviceId?: string;
  staleMic?: boolean;
  onDeviceChange?: (deviceId: string) => void;
  output?: OutputDevice;
  /** `sfu` when the room's live media goes through the media server (#6557). */
  liveMedia?: "mesh" | "sfu";
};

export function useHostRoom(
  input: HostRoomCapture = {},
  options: { hydrate?: boolean } = {},
) {
  const hydrate = options.hydrate ?? true;
  const {
    recordingLocally = false,
    keeperFinalizing = false,
    keeperError = null,
    onRetryKeeper,
    micError = null,
    micPending = false,
    micStatus = null,
    hearing = false,
    monitorError = null,
    stream = null,
    micLost = false,
    onRetryMic,
    onCheckMic,
    micCheckFailed = false,
    devices = NO_DEVICES,
    deviceId = "",
    staleMic = false,
    onDeviceChange,
    output = NO_OUTPUT,
    liveMedia = "mesh",
  } = input;
  const { projectPath, project, selectClip } = useDaw((s) => ({
    projectPath: s.projectPath,
    project: s.project,
    selectClip: s.selectClip,
  }));
  const snapshot = useRecordHostStore((s) => s.snapshot);
  const takeClipping = useRecordHostStore((s) => s.takeClipping);
  const setSnapshot = useRecordHostStore((s) => s.setSnapshot);
  const captureHealth = useRecordHostStore((s) => s.captureHealth);
  const micLive = useRecordHostStore((s) => s.micLive);
  const connected = useRecordHostStore((s) => s.connected);
  const dropped = useRecordHostStore((s) => s.dropped);
  const transportError = useRecordHostStore((s) => s.transportError);
  const setTransportError = useRecordHostStore((s) => s.setTransportError);
  const [guestsSeeNotesError, setGuestsSeeNotesError] = useState<string | null>(
    null,
  );
  const moreSheetOpenRef = useRef(false);
  const setMoreSheetOpen = useCallback((open: boolean) => {
    moreSheetOpenRef.current = open;
  }, []);
  const transportRequestId = useRef(0);
  const sink = useRecordHostStore((s) => s.keeperSink);
  const sinkError = useRecordHostStore((s) => s.keeperStorageError);
  const state = snapshot?.state;
  const recording = state === "recording";
  const paused = state === "paused";
  const captureUnavailable =
    recording && (captureHealth === "pending" || captureHealth === "failed");
  const micLossNeedsAttention = (recording || paused) && micLost;
  const { capture, noAudio: noAudioNeedsAttention } = captureAttention(
    state,
    keeperError ? "failed" : captureHealth,
    micLossNeedsAttention,
  );
  const host = snapshot?.participants.find(
    (person) => person.participant_id === "p_host",
  );
  const micOn = hostRecordsMic(snapshot);
  const hasRemovedParticipant =
    snapshot?.participants.some((person) => person.removed) ?? false;
  const liveComments = useRecordLiveComments({
    token: HOST_COMMENT_QUEUE_TOKEN,
    snapshot,
    me: host ?? null,
    connected,
    send: (commandType, payload, commandId) =>
      sendRecordHostCommand(commandType, payload, commandId),
  });
  const [lookupNonce, setLookupNonce] = useState(0);
  const [lookup, setLookup] = useState<{
    request: HostLookupRequest;
    status: RecordRoomLookup;
    error: string | null;
  }>(() => ({
    request: { projectPath, hydrate, nonce: lookupNonce, setSnapshot },
    status: "checking",
    error: null,
  }));
  const { request, status: roomLookup, error: hydrateError } = lookup;
  const [doneNotice, setDoneNotice] = useState<string | null>(null);
  const [transportBusy, setTransportBusy] = useState(false);
  const [uploadRetryNonce, setUploadRetryNonce] = useState(0);
  if (
    request.projectPath !== projectPath ||
    request.hydrate !== hydrate ||
    request.nonce !== lookupNonce ||
    request.setSnapshot !== setSnapshot
  ) {
    setLookup({
      request: { projectPath, hydrate, nonce: lookupNonce, setSnapshot },
      status: request.projectPath !== projectPath ? "checking" : roomLookup,
      error: hydrate && projectPath ? null : hydrateError,
    });
    if (request.projectPath !== projectPath) setDoneNotice(null);
  }
  const activeLookup = useRef<HostLookupRequest | null>(null);
  useInsertionEffect(() => {
    activeLookup.current = request;
    return () => {
      if (activeLookup.current === request) activeLookup.current = null;
    };
  }, [request]);
  useEffect(() => {
    void prepareHostKeeperStorage().catch(() => undefined);
  }, []);
  const uploadTransport = useMemo(
    () => (projectPath ? hostRecordUploadTransport(projectPath) : null),
    [projectPath],
  );
  const captureSettled = keeperCaptureSettled({
    recordingLocally,
    finalizing: keeperFinalizing,
    error: keeperError ?? null,
  });
  // The host's files are owed only for takes the host's mic joined, not takes recorded with it off.
  const currentTake = snapshot ? findCurrentTake(snapshot) : undefined;
  const hostInCurrentTake =
    host != null &&
    (currentTake?.consented_participant_ids ?? []).includes(
      HOST_PARTICIPANT_ID,
    );
  // Whether this device's keeper recorded the current take: its file is owed from the moment it
  // settles, before the server has its report or a row.
  const keeperTake = useRef<string | null>(null);
  const takeKey = snapshot
    ? `${snapshot.session_id}:${snapshot.take_index}`
    : null;
  if (recordingLocally && takeKey) keeperTake.current = takeKey;
  const keeperRanTake = takeKey !== null && keeperTake.current === takeKey;
  const upload = useRecordUpload({
    enabled: !!snapshot,
    roomState: snapshot?.state,
    captureSettled,
    sessionId: snapshot?.session_id ?? null,
    takeIndex: snapshot?.take_index ?? 0,
    participantId: "p_host",
    transport: uploadTransport,
    sink,
    captureExpected: hostInCurrentTake,
    retryNonce: uploadRetryNonce,
    discardedTakes: discardedTakes(snapshot),
  });
  const keeperActions = useKeeperRecoveryActions({
    sink,
    sessionId: snapshot?.session_id ?? null,
    participantId: "p_host",
    takeIndex: snapshot?.take_index ?? null,
    recoverAllowed: state === "stopped" && captureSettled,
    localSegments: null,
    captureSettled,
    uploadAvailable: uploadTransport !== null,
    onRecovered: () => setUploadRetryNonce((value) => value + 1),
  });
  const roomToneEnabled =
    !!snapshot &&
    micOn &&
    (snapshot.state === "lobby" || snapshot.state === "stopped");
  const roomTone = useRoomToneCapture({
    enabled: roomToneEnabled,
    canUpload: roomToneEnabled,
    stream,
    sessionId: snapshot?.session_id ?? null,
    participantId: HOST_PARTICIPANT_ID,
    takeIndex: snapshot?.take_index,
    eligibleRound:
      host?.consented === true ? snapshot?.room_tone?.round : undefined,
    sink,
    transport: uploadTransport,
  });
  useRoomToneRound({
    snapshot,
    participantId: HOST_PARTICIPANT_ID,
    consented: host?.consented ?? null,
    roomTone: {
      captureReady: roomTone.captureReady,
      record: roomTone.recordMissingBed,
    },
  });
  const hostPoll = useHostUploadPoll(uploadTransport, !!snapshot);
  const hostSegments = hostPoll.segments;
  const control = snapshot ? TAKE_CONTROL[snapshot.state] : null;
  const blockers = snapshot
    ? startBlockerItems(snapshot, {
        storageReady: sink !== null,
        storageError: sinkError,
        capturingRoomTone: roomTone.status === "capturing",
        hostMicOff: !micOn,
      })
    : [];
  const startBlocked =
    control?.commandId === "record.start" && blockers.length > 0;
  const retryStorage = useCallback(() => {
    void retryHostKeeperStorage().catch(() => undefined);
  }, []);

  // A second call in the same tick sees the state's old value; the ref closes that gap.
  const busyNow = useRef(false);
  const runCommandAsync = async (
    commandId: string,
    args: Record<string, unknown> = {},
  ): Promise<HostCommandOutcome> => {
    if (transportBusy || busyNow.current) {
      return { status: "disabled", reason: BUSY_REASON, busy: true };
    }
    const startedProject = projectPath;
    const startedSession = snapshot?.session_id;
    const requestId = ++transportRequestId.current;
    busyNow.current = true;
    setTransportBusy(true);
    setDoneNotice(null);
    try {
      const result = await executePointerCommand(commandId, args);
      const sameContext =
        useDawStore.getState().projectPath === startedProject &&
        useRecordHostStore.getState().snapshot?.session_id === startedSession;
      if (
        sameContext &&
        result.status === "ok" &&
        SHOWN_RESULTS.has(commandId)
      ) {
        setDoneNotice(useDawStore.getState().statusAnnouncement);
      }
      if (
        sameContext &&
        result.status === "disabled" &&
        SHOWN_REFUSALS.has(commandId)
      ) {
        setTransportError(result.reason);
      }
      if (result.status === "ok") return { status: "ok" };
      if (result.status === "disabled") {
        // A stop that finds the take already stopped has done its job: a retry after a half-finished end must not fail on it.
        if (commandId === "record.stop" && alreadyStopped()) {
          return { status: "ok" };
        }
        return { status: "disabled", reason: result.reason };
      }
      return { status: "error", message: `${commandId} is not available.` };
    } catch (err) {
      return { status: "error", message: errorMessage(err) };
    } finally {
      if (transportRequestId.current === requestId) {
        busyNow.current = false;
        setTransportBusy(false);
      }
    }
  };

  const runCommand = (
    commandId: string,
    args: Record<string, unknown> = {},
  ) => {
    void runCommandAsync(commandId, args);
  };

  const setMicOn = (on: boolean) => {
    if (transportBusy || state === "recording" || state === "paused") {
      return;
    }
    const startedProject = projectPath;
    const startedSession = snapshot?.session_id;
    const requestId = ++transportRequestId.current;
    setTransportBusy(true);
    setTransportError(null);
    void submitHostRecordTransport("Consent", { accepted: on })
      .catch((err: unknown) => {
        if (
          useDawStore.getState().projectPath !== startedProject ||
          useRecordHostStore.getState().snapshot?.session_id !== startedSession
        ) {
          return;
        }
        setTransportError(errorMessage(err));
      })
      .finally(() => {
        if (transportRequestId.current === requestId) {
          setTransportBusy(false);
        }
      });
  };

  const setGuestsSeeNotes = (enabled: boolean) => {
    if (transportBusy) {
      return;
    }
    const startedProject = projectPath;
    const startedSession = snapshot?.session_id;
    const requestId = ++transportRequestId.current;
    setTransportBusy(true);
    setGuestsSeeNotesError(null);
    void submitHostRecordTransport("SetGuestsSeeNotes", { enabled })
      .catch((err: unknown) => {
        if (
          useDawStore.getState().projectPath !== startedProject ||
          useRecordHostStore.getState().snapshot?.session_id !== startedSession
        ) {
          return;
        }
        const message = errorMessage(err);
        if (moreSheetOpenRef.current) {
          setGuestsSeeNotesError(message);
        } else {
          useDawStore
            .getState()
            .announceStatus(toastCopy("record.guestsSeeNotesFailed", message), {
              tone: "error",
            });
        }
      })
      .finally(() => {
        if (transportRequestId.current === requestId) {
          setTransportBusy(false);
        }
      });
  };

  const guestsSeeNotesValue = snapshot?.guests_see_notes;
  const currentSessionId = snapshot?.session_id;
  useEffect(() => {
    setGuestsSeeNotesError(null);
  }, [guestsSeeNotesValue, currentSessionId]);

  useEffect(
    () => () => {
      transportRequestId.current += 1;
      busyNow.current = false;
      setTransportBusy(false);
      setTransportError(null);
      setGuestsSeeNotesError(null);
    },
    [projectPath, setTransportError],
  );

  useEffect(() => {
    const { hydrate, projectPath, setSnapshot } = request;
    if (!hydrate || !projectPath) return;
    let cancelled = false;
    const startedAtMs = performance.now();
    const superseded = () =>
      cancelled ||
      activeLookup.current !== request ||
      useDawStore.getState().projectPath !== projectPath;
    void loadHostRecordState(projectPath)
      .then((found) => {
        if (superseded()) return;
        const snap =
          found &&
          found.session_id === useRecordHostStore.getState().endedSessionId
            ? null
            : found;
        setLookup((current) =>
          current.request === request
            ? { ...current, status: snap ? "found" : "none" }
            : current,
        );
        if (!snap) {
          const { receivedAtMs } = useRecordHostStore.getState();
          if (receivedAtMs === null || receivedAtMs < startedAtMs) {
            setSnapshot(null);
          }
          return;
        }
        const current = useRecordHostStore.getState().snapshot;
        if (shouldApplyRecordSnapshot(snap, current)) {
          setSnapshot(snap);
        }
      })
      .catch((err: unknown) => {
        if (superseded()) return;
        const message = errorMessage(err);
        setLookup((current) =>
          current.request === request
            ? { ...current, status: "failed", error: message }
            : current,
        );
      });
    return () => {
      cancelled = true;
    };
  }, [request]);

  const recheck = useCallback(() => setLookupNonce((value) => value + 1), []);
  /** A state read for the server's unsaved counts, which a socket frame lacks; the room it shows is kept if newer. */
  const fetchUnsaved = useCallback(
    async (sessionId: string): Promise<EndUnsavedRead> => {
      if (!projectPath) return { kind: "gone" };
      const found = await loadHostRecordState(projectPath);
      if (!found || found.session_id !== sessionId) return { kind: "gone" };
      const store = useRecordHostStore.getState();
      if (
        found.session_id !== store.endedSessionId &&
        shouldApplyRecordSnapshot(found, store.snapshot)
      ) {
        store.setSnapshot(found);
      }
      const unsaved = unsavedOf(found);
      return unsaved ? { kind: "counts", unsaved } : { kind: "gone" };
    },
    [projectPath],
  );
  const forgetRoom = useCallback((sessionId: string) => {
    const shown =
      useRecordHostStore.getState().snapshot?.session_id === sessionId;
    useRecordHostStore.getState().markEnded(sessionId);
    if (shown) {
      setLookup((current) => ({ ...current, status: "none" }));
    }
  }, []);
  const resumeUpload = useCallback(
    () => setUploadRetryNonce((value) => value + 1),
    [],
  );
  const offline = dropped && (state === "recording" || state === "paused");
  const reconnectCopy = snapshot
    ? hostReconnectPauseCopyFromSnapshot(snapshot)
    : null;
  const micCopy =
    micStatus && micStatus !== "lost" ? copyForMicStatus(micStatus) : null;
  const micFailed =
    micStatus && micStatus !== "lost" ? micGrantFailed(micStatus) : false;

  const jumpFor = (
    region: TakeClipRegion,
    takeIndex?: number,
    participantId = HOST_PARTICIPANT_ID,
  ): (() => void) | null => {
    if (!snapshot) {
      return null;
    }
    const hit = project
      ? sourceIdPointToTimeline(
          project.clips.tracks,
          recordSourceId(
            snapshot.session_id,
            takeIndex ?? snapshot.take_index,
            participantId,
            region.segmentIndex,
          ),
          region.segmentStartMs / 1000,
        )
      : null;
    if (!hit) {
      return null;
    }
    return () => {
      selectClip(hit.clip.id, hit.trackId, undefined, null);
      void seekTransport(hit.timelineSec, null);
    };
  };

  return {
    capture: {
      recordingLocally,
      keeperFinalizing,
      keeperError,
      onRetryKeeper,
      micError,
      micPending,
      micStatus,
      hearing,
      monitorError,
      stream,
      micLost,
      onRetryMic,
      onCheckMic,
      micCheckFailed,
      devices,
      deviceId,
      staleMic,
      onDeviceChange,
      output,
      liveMedia,
    },
    snapshot,
    state,
    host,
    hasRemovedParticipant,
    connected,
    dropped,
    offline,
    takeClipping,
    transportError,
    setTransportError,
    hydrateError,
    roomLookup,
    recheck,
    forgetRoom,
    doneNotice,
    transportBusy,
    guestsSeeNotesError,
    setGuestsSeeNotes,
    setMoreSheetOpen,
    micOn,
    setMicOn,
    runCommand,
    runCommandAsync,
    sink,
    sinkError,
    upload,
    keeperActions,
    roomTone,
    hostSegments,
    hostSegmentsSeq: hostPoll.answeredSeq,
    refreshHostSegments: hostPoll.refresh,
    hostPollOwner: hostPoll.owner,
    fetchUnsaved,
    captureSettled,
    keeperRanTake,
    control,
    blockers,
    startBlocked,
    retryStorage,
    resumeUpload,
    liveComments,
    captureAttention: capture,
    micLive,
    captureUnavailable,
    micLossNeedsAttention,
    noAudioNeedsAttention,
    reconnectCopy,
    micCopy,
    micFailed,
    jumpFor,
    setMuted: (muted: boolean) => sendRecordHostCommand("SetMuted", { muted }),
  };
}

export type HostRoom = ReturnType<typeof useHostRoom>;
