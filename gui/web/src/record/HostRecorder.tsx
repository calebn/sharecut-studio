import { type ReactNode, useEffect } from "react";
import { HostRoomVideo } from "../panels/HostRoomVideo";
import { useDawStore } from "../state/dawStore";
import { useDirectVideoReceiver } from "./directVideo/useDirectVideoReceiver";
import { withLiveKeys } from "./e2ee/hostLinkKeys";
import { hostLiveError, useHostLiveE2ee } from "./e2ee/liveSetup";
import { HostRoomProvider, KeeperBusyContext } from "./hostRoomContext";
import { useRecordHostStore } from "./hostStore";
import { sendRecordHostCommand } from "./hostWire";
import { exposeE2eLinkKeys } from "./monitor/e2eHook";
import { useRecordMonitor } from "./monitor/useRecordMonitor";
import { useCallHealthReport } from "./useCallHealthReport";
import { useHostCloseGuard } from "./useHostCloseGuard";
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
  useHostCloseGuard(hostKeeper);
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
  useDirectVideoReceiver(
    projectPath,
    enabled && hostIce.ready ? hostKeeper.snapshot : null,
    hostIce.iceServers,
  );
  const takeState = hostKeeper.snapshot?.state;
  useCallHealthReport(
    projectPath,
    enabled &&
      Boolean(hostKeeper.snapshot?.video_enabled) &&
      (takeState === "recording" || takeState === "paused"),
    hostMonitor.linkStats,
  );
  const hostOutput = useOutputDevice(hostMonitor);
  const setHostPeerLevels = useRecordHostStore((s) => s.setPeerLevels);
  useEffect(() => {
    setHostPeerLevels(hostMonitor.levels);
  }, [hostMonitor.levels, setHostPeerLevels]);
  const setHostStaleLinks = useRecordHostStore((s) => s.setPeerStaleLinks);
  useEffect(() => {
    setHostStaleLinks(hostMonitor.staleLinks);
  }, [hostMonitor.staleLinks, setHostStaleLinks]);
  const setHostCantHear = useRecordHostStore((s) => s.setPeerCantHear);
  useEffect(() => {
    setHostCantHear(hostMonitor.cantHear);
  }, [hostMonitor.cantHear, setHostCantHear]);

  // Browser tests only: guests get the keyed links the Invite sheet would give.
  useEffect(() => exposeE2eLinkKeys(withLiveKeys), []);

  const recordStageActive = useDawStore((s) => s.stage === "record");
  const hostRoom = useHostRoom(
    {
      recordingLocally: hostKeeper.recordingLocally,
      keeperFinalizing: hostKeeper.finalizing,
      keeperError: hostKeeper.error,
      incompleteTakes: hostKeeper.incompleteTakes,
      onRetryKeeper: hostKeeper.retry,
      micError: hostKeeper.micError,
      micPending: hostKeeper.micPending,
      micStatus: hostKeeper.micStatus,
      hearing: hostMonitor.hearing,
      monitorError: hostLiveError(hostE2ee, hostMonitor.error),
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
      {enabled ? <HostRoomVideo projectPath={projectPath} /> : null}
    </HostRoomProvider>
  );
}
