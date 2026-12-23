import { useCallback, useEffect, useRef, useState } from "react";
import { registerDawWebMcpTools } from "./agentic/webmcp";
import { loadHostIceServers } from "./api";
import { runPointerCommand } from "./commands/pointer";
import { registerDawCommands } from "./commands/register";
import { useDesktopCloseGuard } from "./desktop/useDesktopCloseGuard";
import { FeedbackToast } from "./feedback/FeedbackToast";
import { HelpHost } from "./home/HelpHost";
import { EditorCutTotalProvider } from "./hooks/EditorCutTotalProvider";
import { useAutoRefreshMix } from "./hooks/useAutoRefreshMix";
import { useBackOnline } from "./hooks/useBackOnline";
import { useDocumentTitle } from "./hooks/useDocumentTitle";
import { useFrozenReviewSync } from "./hooks/useFrozenReviewSync";
import { useGuestSyncAndProjectPoll } from "./hooks/useGuestSyncAndProjectPoll";
import { useHostSync } from "./hooks/useHostSync";
import { ProfilePreparationProvider } from "./hooks/useLevelProfileWarm";
import { usePendingMixWarm } from "./hooks/usePendingMixWarm";
import { usePipelineJob } from "./hooks/usePipelineJob";
import { usePointerType } from "./hooks/usePointerType";
import { useProjectBootstrap } from "./hooks/useProjectBootstrap";
import { useDawKeymapListener } from "./keymap/listener";
import { ModelsSheet } from "./models";
import { VideoStudioHost } from "./panels/VideoStudioHost";
import {
  isHostRecordBusy,
  isHostRecordBusyNow,
  useHostRecordRecovery,
  useRecordHostStore,
} from "./record";
import { HostRoomProvider } from "./record/hostRoomContext";
import { sendRecordHostCommand } from "./record/hostWire";
import { useRecordMonitor } from "./record/monitor/useRecordMonitor";
import { useHostKeeperCapture } from "./record/useHostKeeperCapture";
import { useHostRoom } from "./record/useHostRoom";
import { useOutputDevice } from "./record/useOutputDevice";
import { SegmentLibrarySheet } from "./segments";
import { SettingsHost } from "./settings/SettingsHost";
import { isShareProjectKey } from "./shareMode";
import { type ShellFailure, waitsForConnection } from "./shellLoadFailure";
import { CommandPalette } from "./stage/dialogs/CommandPalette";
import { HostMcpDialog } from "./stage/dialogs/HostMcpDialog";
import { EDIT_SHEETS } from "./stage/edit/editSheets";
import { InsertSegmentHost } from "./stage/edit/InsertSegmentHost";
import { SaveSegmentHost } from "./stage/edit/SaveSegmentHost";
import { registerAfterCutNav } from "./stage/edit/script/afterCutNav";
import { registerCutToast } from "./stage/edit/script/cutToast";
import { StageFrame } from "./stage/frame/StageFrame";
import { useLandingStage } from "./stage/frame/useLandingStage";
import { BounceRunnerProvider } from "./stage/hosts/bounceRunner";
import { ExportFlowProvider } from "./stage/hosts/exportFlow";
import { FindMoreFlowProvider } from "./stage/hosts/findMoreFlow";
import type { LoadFailure } from "./stage/hosts/hostModels";
import { StageHost } from "./stage/hosts/StageHost";
import { ShareFlowProvider } from "./stage/hosts/shareFlow";
import { useDawStore } from "./state/dawStore";
import "./services/restoreWait";
import { selectPublishKey } from "./state/publishKey";
import { requestSavedCopyReopen, useReadsSavedCopy } from "./state/savedCopy";
import type { DawState } from "./state/types";
import { pickDaw, useDaw } from "./state/useDaw";
import { stageLabel } from "./system/verbs";
import { FollowEngine, TransportEngine } from "./TransportEngine";
import { registerWordListUndoWatch } from "./transcript/wordListOffer";
import { usePressedControl } from "./ui";
import { homeUrl, projectNameFromPath } from "./utils/projectUrl";

let commandsRegistered = false;

const selectDawAppFields = pickDaw(
  "projectPath",
  "setProject",
  "isPlaying",
  "applyAgentSession",
  "buildViewerSnapshot",
  "lastAppliedRevision",
  "lastAppliedCommandId",
  "pipelineJob",
  "setPipelineJob",
  "activityJob",
  "setActivityJob",
  "setActivityRunningCount",
  "setVideoJob",
  "setDebleedJob",
  "setHostMcpDialogOpen",
  "setModelsSheetOpen",
  "setSegmentLibraryOpen",
);

const selectDawAppDerived = (s: DawState) => ({
  hasProject: Boolean(s.project),
  projectName: s.project?.meta.name ?? null,
  suppressPublish: s.suppressPublish || s.sourcePreview !== null,
});

/**
 * All projects from the cover for a failed first read. When this computer is
 * open on a different episode, closing the project would close that one, so
 * that case only goes to Home.
 */
function goHome(cause: ShellFailure) {
  if (cause.audience === "host" && cause.kind === "elsewhere") {
    window.location.assign(homeUrl(window.location.href));
    return;
  }
  runPointerCommand("project.home");
}

function shellLoadFailure(
  cause: ShellFailure | null,
  projectPath: string,
  trying: boolean,
  onRetry: () => void,
): LoadFailure | null {
  if (!cause) return null;
  const host = cause.audience === "host";
  return {
    source: "shell",
    cause,
    // A guest's path is a share key, which is no name to print.
    name: host ? projectNameFromPath(projectPath) : "",
    onRetry,
    trying,
    onHome: host ? () => goHome(cause) : undefined,
  };
}

function setSetupWaitingProject(setupWaitingProject: string | null) {
  if (useDawStore.getState().setupWaitingProject !== setupWaitingProject)
    useDawStore.setState({ setupWaitingProject });
}

export function DawApp({ guestShare = false }: { guestShare?: boolean }) {
  const {
    projectPath,
    setProject,
    isPlaying,
    applyAgentSession,
    buildViewerSnapshot,
    lastAppliedRevision,
    lastAppliedCommandId,
    pipelineJob,
    setPipelineJob,
    activityJob,
    setActivityJob,
    setActivityRunningCount,
    setVideoJob,
    setDebleedJob,
    setHostMcpDialogOpen,
    setModelsSheetOpen,
    setSegmentLibraryOpen,
  } = useDaw(selectDawAppFields);
  const hostMcpDialogOpen = useDaw((s) => s.chrome.hostMcpDialogOpen);
  const modelsSheetOpen = useDaw((s) => s.chrome.modelsSheetOpen);
  const segmentLibraryOpen = useDaw((s) => s.chrome.segmentLibraryOpen);
  const { hasProject, projectName, suppressPublish } =
    useDaw(selectDawAppDerived);
  const publishKey = useDawStore(selectPublishKey);

  const {
    failure: bootstrapFailure,
    retrying: bootstrapRetrying,
    attempt: bootstrapAttempt,
    retry: retryBootstrap,
  } = useProjectBootstrap(projectPath);
  useBackOnline(
    waitsForConnection(bootstrapFailure, bootstrapRetrying),
    bootstrapAttempt,
    retryBootstrap,
  );

  const readsSavedCopy = useReadsSavedCopy();
  const wasSavedCopy = useRef(readsSavedCopy);
  useEffect(() => {
    const wasCopy = wasSavedCopy.current;
    wasSavedCopy.current = readsSavedCopy;
    if (wasCopy && !readsSavedCopy && bootstrapFailure) retryBootstrap();
  }, [readsSavedCopy, bootstrapFailure, retryBootstrap]);

  useFrozenReviewSync(projectPath);
  const syncEnabled = !guestShare && !isShareProjectKey(projectPath);
  const guestSyncEnabled = guestShare || isShareProjectKey(projectPath);
  const pipelineEnabled = syncEnabled;

  usePipelineJob(pipelineJob, setPipelineJob, {
    enabled: pipelineEnabled,
    projectPath,
    setSetupWaitingProject,
    activityJob,
    setActivityJob,
    setActivityRunningCount,
    setVideoJob,
    setDebleedJob,
  });

  useHostSync(
    projectPath,
    applyAgentSession,
    buildViewerSnapshot,
    suppressPublish,
    lastAppliedRevision,
    lastAppliedCommandId,
    isPlaying,
    publishKey,
    syncEnabled,
  );
  useGuestSyncAndProjectPoll(projectPath, applyAgentSession, setProject, {
    hostSyncEnabled: syncEnabled,
    guestSyncEnabled,
  });
  useAutoRefreshMix(syncEnabled);
  usePendingMixWarm(syncEnabled);
  usePointerType();
  usePressedControl();
  useLandingStage();

  useEffect(() => {
    if (!commandsRegistered) {
      registerDawCommands();
      registerCutToast();
      registerWordListUndoWatch();
      registerAfterCutNav();
      commandsRegistered = true;
    }
  }, []);

  useEffect(() => registerDawWebMcpTools(), []);

  useDawKeymapListener();
  const hostKeeper = useHostKeeperCapture(
    !guestShare && !isShareProjectKey(projectPath),
  );
  const hostRecordBusy = useRecordHostStore(isHostRecordBusy);
  useHostRecordRecovery(projectPath, syncEnabled && hasProject);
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
  const hostIceKey =
    syncEnabled && recordSessionId && projectPath
      ? `${projectPath}\0${recordSessionId}`
      : null;
  const [hostIce, setHostIce] = useState<{
    key: string;
    iceServers: RTCIceServer[];
    expiresAtMs: number | null;
    liveMedia: "mesh" | "sfu" | null;
  } | null>(null);
  useEffect(() => {
    if (!hostIceKey || !projectPath) {
      return;
    }
    const controller = new AbortController();
    void loadHostIceServers(projectPath, controller.signal)
      .then((bundle) => {
        if (!controller.signal.aborted) {
          setHostIce({
            key: hostIceKey,
            iceServers: bundle.iceServers,
            expiresAtMs: bundle.expiresAtMs,
            liveMedia: bundle.liveMedia,
          });
        }
      })
      .catch(() => undefined);
    return () => {
      controller.abort();
    };
  }, [hostIceKey, projectPath]);
  const activeHostIce = hostIce?.key === hostIceKey ? hostIce : null;
  const refreshHostIceServers = useCallback(async () => {
    const bundle = await loadHostIceServers(projectPath);
    return bundle.ok ? bundle : null;
  }, [projectPath]);
  const hostMonitor = useRecordMonitor({
    enabled: hostKeeper.monitorEnabled,
    localId: hostKeeper.snapshot ? "p_host" : null,
    role: "host",
    snapshot: hostKeeper.snapshot,
    localStream: hostKeeper.stream,
    muted: hostKeeper.muted,
    send: (payload) => sendRecordHostCommand("Signal", payload),
    liveMedia: activeHostIce?.liveMedia ?? "mesh",
    sendLive: (payload) => sendRecordHostCommand("Live", payload),
    iceServers: activeHostIce?.iceServers,
    iceExpiresAtMs: activeHostIce?.expiresAtMs ?? null,
    refreshIceServers: hostIceKey ? refreshHostIceServers : undefined,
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
      monitorError: hostMonitor.error,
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
    },
    { hydrate: syncEnabled && recordStageActive },
  );

  const stage = useDawStore((s) => s.stage);
  // The page title says where you are first, so a tab, a window list and a screen
  // reader read "Deliver | Episode" before the name (#6510, DA-10).
  useDocumentTitle(
    projectName ? `${stageLabel(stage)} | ${projectName}` : null,
  );

  const loadFailure = shellLoadFailure(
    bootstrapFailure,
    projectPath,
    bootstrapRetrying,
    retryBootstrap,
  );

  const engines = (
    <>
      <TransportEngine />
      <FollowEngine />
    </>
  );

  return (
    <HostRoomProvider value={hostRoom}>
      <ExportFlowProvider>
        <BounceRunnerProvider>
          <FindMoreFlowProvider>
            <ShareFlowProvider>
              {engines}
              <div data-daw-app-chrome>
                <EditorCutTotalProvider>
                  <ProfilePreparationProvider
                    enabled={syncEnabled && hasProject}
                    recordingBusy={
                      hostRecordBusy ||
                      hostKeeper.recordingLocally ||
                      hostKeeper.finalizing
                    }
                    recordBusyNow={isHostRecordBusyNow}
                  >
                    <StageFrame guestShare={guestShare} sheets={EDIT_SHEETS}>
                      {(viewAnchor) => (
                        <>
                          <StageHost
                            viewAnchor={viewAnchor}
                            guestShare={guestShare}
                            loadFailure={loadFailure}
                            onRetryLoad={() => {
                              retryBootstrap();
                              requestSavedCopyReopen();
                            }}
                          />
                        </>
                      )}
                    </StageFrame>
                  </ProfilePreparationProvider>
                </EditorCutTotalProvider>
                <VideoStudioHost />
              </div>
              <CommandPalette />
              <HostMcpDialog
                open={hostMcpDialogOpen}
                onClose={() => setHostMcpDialogOpen(false)}
                hasProject={hasProject}
              />
              <HelpHost />
              <SettingsHost />
              <SaveSegmentHost />
              <InsertSegmentHost />
              {syncEnabled ? (
                <ModelsSheet
                  open={modelsSheetOpen}
                  onClose={() => setModelsSheetOpen(false)}
                />
              ) : null}
              <SegmentLibrarySheet
                open={segmentLibraryOpen}
                onClose={() => setSegmentLibraryOpen(false)}
              />
              <FeedbackToast />
            </ShareFlowProvider>
          </FindMoreFlowProvider>
        </BounceRunnerProvider>
      </ExportFlowProvider>
    </HostRoomProvider>
  );
}
