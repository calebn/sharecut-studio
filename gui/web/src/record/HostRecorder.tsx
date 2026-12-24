import { type ReactNode, useEffect } from "react";
import { useDesktopCloseGuard } from "../desktop/useDesktopCloseGuard";
import { useDawStore } from "../state/dawStore";
import {
  LIVE_E2EE_HOST_ERROR,
  liveLockCopy,
  useHostLiveE2ee,
} from "./e2ee/liveSetup";
import { HostRoomProvider, KeeperBusyContext } from "./hostRoomContext";
import { useRecordHostStore } from "./hostStore";
import { sendRecordHostCommand } from "./hostWire";
import { useRecordMonitor } from "./monitor/useRecordMonitor";
import { useHostKeeperCapture } from "./useHostKeeperCapture";
import { useHostRecordRecovery } from "./useHostRecordRecovery";
import { useHostRoom } from "./useHostRoom";
import { useHostRoomIce } from "./useHostRoomIce";
import { useOutputDevice } from "./useOutputDevice";

/**
 * The host's microphone, keeper, room audio and close guard, for as long as an episode
 * is open. Only `HostDawApp` loads it: a guest on a review link never records here.
 */
export function HostRecorder({
  enabled,
  children,
}: {
  enabled: boolean;
  children: ReactNode;
}) {
  const projectPath = useDawStore((s) => s.projectPath);
  const hasProject = useDawStore((s) => Boolean(s.project));
  const hostKeeper = useHostKeeperCapture(enabled);
  useHostRecordRecovery(projectPath, enabled && hasProject);
  const hostStartPending = useRecordHostStore((s) => s.startPending);
  useDesktopCloseGuard(
    hostStartPending ||
      hostKeeper.recordingLocally ||
      hostKeeper.finalizing ||
      hostKeeper.snapshot?.state === "recording" ||
      hostKeeper.snapshot?.state === "paused",
    "host",
    hostKeeper.snapshot !== null,
  );
  const recordSessionId = hostKeeper.snapshot?.session_id ?? null;
  const hostIce = useHostRoomIce(projectPath, enabled ? recordSessionId : null);
  const hostE2ee = useHostLiveE2ee(recordSessionId, hostIce.liveMedia);
  const hostMonitor = useRecordMonitor({
    enabled: hostKeeper.monitorEnabled && hostIce.ready && !hostE2ee.blocked,
    localId: hostKeeper.snapshot ? "p_host" : null,
    role: "host",
    snapshot: hostKeeper.snapshot,
    localStream: hostKeeper.stream,
    muted: hostKeeper.muted,
    send: (payload) => sendRecordHostCommand("Signal", payload),
    liveMedia: hostIce.liveMedia,
    sendLive: (payload) => sendRecordHostCommand("Live", payload),
    e2ee: hostE2ee.setup,
    e2eeRequired: hostE2ee.required,
    sendE2ee: (payload) => sendRecordHostCommand("E2ee", payload),
    iceServers: hostIce.iceServers,
    iceExpiresAtMs: hostIce.expiresAtMs,
    refreshIceServers: hostIce.refreshIceServers,
  });
  const hostOutput = useOutputDevice(hostMonitor);
  const setHostPeerLevels = useRecordHostStore((s) => s.setPeerLevels);
  useEffect(() => {
    setHostPeerLevels(hostMonitor.levels);
  }, [hostMonitor.levels, setHostPeerLevels]);

  const recordStageActive = useDawStore((s) => s.stage === "record");
  const hostRoom = useHostRoom(
    {
      recordingLocally: hostKeeper.recordingLocally,
      keeperFinalizing: hostKeeper.finalizing,
      keeperError: hostKeeper.error,
      onRetryKeeper: hostKeeper.retry,
      micError: hostKeeper.micError,
      micPending: hostKeeper.micPending,
      micStatus: hostKeeper.micStatus,
      hearing: hostMonitor.hearing,
      // A browser that can't encrypt says so; keys that couldn't be had (tried again by
      // itself) show as the room not heard.
      monitorError:
        (hostE2ee.lock && liveLockCopy(hostE2ee.lock)) ??
        hostMonitor.error ??
        (hostE2ee.failed ? LIVE_E2EE_HOST_ERROR : null),
      stream: hostKeeper.stream,
      micLost: hostKeeper.micLost,
      onRetryMic: hostKeeper.retryMic,
      onCheckMic: hostKeeper.checkMic,
      micCheckFailed: hostKeeper.micCheckFailed,
      devices: hostKeeper.devices,
      deviceId: hostKeeper.deviceId,
      staleMic: hostKeeper.staleMic,
      onDeviceChange: hostKeeper.setDeviceId,
      output: hostOutput,
      liveMedia: hostIce.liveMedia,
    },
    { hydrate: enabled && recordStageActive },
  );

  return (
    <HostRoomProvider value={hostRoom}>
      <KeeperBusyContext.Provider
        value={hostKeeper.recordingLocally || hostKeeper.finalizing}
      >
        {children}
      </KeeperBusyContext.Provider>
    </HostRoomProvider>
  );
}
