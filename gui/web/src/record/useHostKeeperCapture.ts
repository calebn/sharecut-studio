import { useCallback, useEffect, useRef, useState } from "react";
import { isShareProjectKey } from "../shareMode";
import { useDaw } from "../state/useDaw";
import { readLocal, writeLocal } from "../utils/storage";
import { prepareHostKeeperStorage } from "./hostKeeperStorage";
import { hostRecordsMic } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { sendRecordHostCommand } from "./hostWire";
import type { TakeClipping } from "./keeper/clipRegions";
import { useKeeperCapture } from "./keeper/useKeeperCapture";
import { type MicPermissionStatus, statusFromGumError } from "./micPermission";
import { hostKeeperResetKey, type RecordSnapshot } from "./types";
import { keeperCaptureSettled } from "./upload/useRecordUpload";
import { useMicStream } from "./useMicStream";
import { useTakeClipping } from "./useTakeClipping";

const HOST_MIC_KEY = "record:host:mic";

export function useHostKeeperCapture(enabled = true): {
  error: string | null;
  incompleteTakes?: readonly number[];
  micError: string | null;
  micPending: boolean;
  micStatus: MicPermissionStatus | null;
  recordingLocally: boolean;
  retry: () => void;
  finalizing: boolean;
  stream: MediaStream | null;
  muted: boolean;
  monitorEnabled: boolean;
  snapshot: RecordSnapshot | null;
  micLost: boolean;
  retryMic: () => void;
  devices: MediaDeviceInfo[];
  deviceId: string;
  staleMic: boolean;
  setDeviceId: (deviceId: string) => void;
  noAudio: boolean;
  micCheckFailed: boolean;
  checkMic: () => void;
  clipping: TakeClipping | null;
} {
  const { projectPath } = useDaw((s) => ({ projectPath: s.projectPath }));
  const snapshot = useRecordHostStore((s) => s.snapshot);
  const setSnapshot = useRecordHostStore((s) => s.setSnapshot);
  const connected = useRecordHostStore((s) => s.connected);
  const sink = useRecordHostStore((s) => s.keeperSink);
  const setCaptureHealth = useRecordHostStore((s) => s.setCaptureHealth);
  const setMicLive = useRecordHostStore((s) => s.setMicLive);
  const setMicMissing = useRecordHostStore((s) => s.setMicMissing);
  const pathRef = useRef(projectPath);

  useEffect(() => {
    if (pathRef.current !== projectPath) {
      pathRef.current = projectPath;
      setSnapshot(null);
    }
  }, [projectPath, setSnapshot]);

  const share = isShareProjectKey(projectPath);
  const hostOn = enabled && !share && hostRecordsMic(snapshot);
  const sessionId = snapshot?.session_id ?? null;
  const roomState = snapshot?.state ?? null;
  const keeperLive = roomState === "recording" || roomState === "paused";
  const takeKey = sessionId
    ? `${sessionId}:${snapshot?.take_index ?? -1}`
    : null;
  const [liveTake, setLiveTake] = useState<string | null>(() =>
    hostOn && keeperLive ? takeKey : null,
  );
  const nextLiveTake =
    !hostOn || !takeKey ? null : keeperLive ? takeKey : liveTake;
  if (nextLiveTake !== liveTake) {
    setLiveTake(nextLiveTake);
  }
  const keeperActive =
    keeperLive ||
    (roomState === "stopped" && takeKey !== null && nextLiveTake === takeKey);
  const micLive = hostOn && !!snapshot;
  const host = snapshot?.participants.find(
    (person) => person.participant_id === "p_host",
  );
  const resetKey = hostKeeperResetKey(snapshot);
  const lastActivityBeatRef = useRef<number | null>(null);
  const onKeeperActivity = useCallback(() => {
    const now = performance.now();
    if (
      lastActivityBeatRef.current !== null &&
      now - lastActivityBeatRef.current < 5_000
    ) {
      return;
    }
    if (sendRecordHostCommand("Heartbeat")) {
      lastActivityBeatRef.current = now;
    }
  }, []);

  useEffect(() => {
    if (hostOn && keeperLive && !sink) {
      void prepareHostKeeperStorage().catch(() => undefined);
    }
  }, [hostOn, keeperLive, sink]);

  const [deviceId, setDeviceId] = useState(() => readLocal(HOST_MIC_KEY) || "");
  const mic = useMicStream(micLive, deviceId, resetKey);
  const micOpen = micLive && mic.stream !== null;
  useEffect(() => {
    setMicLive(micOpen);
    return () => setMicLive(false);
  }, [micOpen, setMicLive]);
  const micMissing = micLive && !micOpen;
  useEffect(() => {
    setMicMissing(micMissing);
    return () => setMicMissing(false);
  }, [micMissing, setMicMissing]);
  const staleMic = mic.staleDeviceId !== null;
  useEffect(() => {
    // A dead id is forgotten in storage without re-opening the stream.
    writeLocal(HOST_MIC_KEY, staleMic ? "" : deviceId);
  }, [deviceId, staleMic]);
  const keeper = useKeeperCapture({
    enabled: hostOn && keeperActive && sink !== null,
    role: "host",
    snapshot,
    participantId: hostOn ? "p_host" : null,
    muted: host?.muted ?? false,
    consented: true,
    stream: mic.stream,
    sink,
    resetKey,
    onActivity: onKeeperActivity,
    reportSegments: (takeIndex, segments) => {
      sendRecordHostCommand("SegmentReport", {
        take_index: takeIndex,
        segments,
      });
    },
  });
  const clipping = useTakeClipping({
    sink,
    sessionId,
    participantId: hostOn ? "p_host" : null,
    takeIndex: snapshot?.take_index ?? -1,
    roomState: snapshot?.state,
    captureSettled: keeperCaptureSettled(keeper),
    live: keeper.clipping,
  });
  const setTakeClipping = useRecordHostStore((s) => s.setTakeClipping);
  useEffect(() => {
    setTakeClipping(clipping);
  }, [clipping, setTakeClipping]);
  useEffect(() => () => setTakeClipping(null), [setTakeClipping]);
  useEffect(() => {
    if (
      !hostOn ||
      !sessionId ||
      keeper.recordingLocally ||
      (roomState !== "lobby" && roomState !== "paused")
    ) {
      return;
    }
    const timer = window.setInterval(onKeeperActivity, 5_000);
    return () => window.clearInterval(timer);
  }, [hostOn, sessionId, roomState, keeper.recordingLocally, onKeeperActivity]);

  let micStatus: MicPermissionStatus | null = null;
  if (hostOn && snapshot) {
    if (mic.error) {
      micStatus = mic.errorName
        ? (statusFromGumError(mic.errorName) ?? "error")
        : "error";
    } else if (mic.pending || (!mic.lost && !mic.stream)) {
      micStatus = "prompting";
    } else if (mic.stream) {
      micStatus = "granted";
    }
  }

  useEffect(() => {
    const health =
      roomState !== "recording" || !hostOn
        ? null
        : keeper.error || (!mic.pending && !mic.stream)
          ? "failed"
          : !mic.stream
            ? "pending"
            : keeper.noAudio
              ? "silent"
              : null;
    setCaptureHealth(health);
    return () => setCaptureHealth(null);
  }, [
    hostOn,
    keeper.error,
    keeper.noAudio,
    mic.pending,
    mic.stream,
    roomState,
    setCaptureHealth,
  ]);

  return {
    error: keeper.error,
    incompleteTakes: keeper.incompleteTakes,
    micError: mic.error,
    micPending: Boolean(mic.pending),
    micStatus,
    recordingLocally: keeper.recordingLocally,
    retry: keeper.retry,
    finalizing: keeper.finalizing,
    stream: mic.stream,
    muted: host?.muted ?? false,
    monitorEnabled: hostOn && !!snapshot && connected,
    snapshot,
    micLost: mic.lost,
    retryMic: mic.retry,
    devices: mic.devices,
    deviceId,
    staleMic,
    setDeviceId,
    noAudio: keeper.noAudio,
    micCheckFailed: keeper.micCheckFailed,
    checkMic: keeper.checkMic,
    clipping,
  };
}
