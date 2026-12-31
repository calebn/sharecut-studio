import {
  useCallback,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { loadSessionMeta, loadSessionState, postSessionState } from "../api";
import {
  applyDocumentSnapshot,
  refreshDocumentDisplay,
  retireCommandDraft,
} from "../document/applyDocumentUpdate";
import {
  activateDocumentScope,
  documentAuthority,
  isCurrentDocumentScope,
} from "../document/authorityState";
import type { DocumentSnapshot } from "../document/projectPatch";
import { applyServerClock } from "../presence/clock";
import {
  handlePresenceWsFrame,
  type PresenceCarryingFrame,
} from "../presence/presenceFrames";
import { usePresencePublisher } from "../presence/usePresencePublisher";
import {
  answerInviteKeysRequest,
  bindRecordHostSend,
  emitRecordE2ee,
  emitRecordLive,
  emitRecordSignal,
  isInviteKeysRequest,
  isRecordE2ee,
  isRecordLiveFrame,
  isRecordSignal,
  type RecordSnapshot,
  useRecordHostStore,
} from "../record";
import { requestHostDrainLazy } from "../services/offlineQueue/requestDrainLazy";
import {
  mergeSessionAppliedDelta,
  type SessionAppliedDelta,
  sessionAppliedHasGap,
  withAgentAppliedAuthority,
} from "../session/appliedDelta";
import {
  type AppliedCursor,
  advanceCursorIfNewer,
  baselineFromSnapshot,
  sessionPollAlreadyApplied,
  shouldApplyRemote,
  shouldHandleWsMessage,
} from "../session/dedupe";
import { createRosterRequester } from "../session/rosterRequest";
import type { WsSender } from "../session/wsSend";
import { getSessionToken } from "../sessionAuth";
import { isHostMoveFenced } from "../state/commandSendOwnership";
import { useDawStore } from "../state/dawStore";
import { noteLiveApprovalChanged } from "../state/liveApprovalSync";
import { SANITY_POLL_MS } from "../state/syncCadence";
import { openPlaneSocket, type PlaneSocketContext } from "../sync/planeSocket";
import type { SessionState, ViewerSessionSnapshot } from "../types/session";
import { HOST_SESSION_LABEL } from "../utils/commentAuthor";
import { documentClientId } from "../utils/documentClient";
import { useStableCallback } from "../utils/useStableCallback";
import { useFileMetaPoll } from "./useFileMetaPoll";

const PLAYHEAD_HEARTBEAT_MS = 200;
const DISCRETE_DEBOUNCE_MS = 50;

const VIEWER_STATE_ECHO_TIMEOUT_MS = 1500;

type ViewerStateWait = { timers: number[] };

function stopViewerStateWait(wait: ViewerStateWait): void {
  for (const timer of wait.timers) {
    window.clearTimeout(timer);
  }
  wait.timers.length = 0;
}

type SessionWireMsg = PresenceCarryingFrame & {
  type: string;
  code?: string;
  plane: "session";
  server_time_ns?: number;
  server_seq?: number;
  prev_seq?: number;
  snapshot?: SessionAppliedDelta;
  command?: {
    role?: string;
    type?: string;
    client_id?: string;
    command_id?: string;
  };
};

type DocumentWireMsg = {
  plane: "document";
  type: string;
  snapshot?: DocumentSnapshot;
  command?: { type?: string; client_id?: string; command_id?: string };
};
type RecordWireMsg = {
  plane: "record";
  type: string;
  code?: string;
  /** `null` on a Snapshot frame is the server's "no room" answer to the attach pass. */
  snapshot?: RecordSnapshot | null;
};
type HostWireMsg = SessionWireMsg | DocumentWireMsg | RecordWireMsg;

function wsUrl(projectPath: string, clientId: string): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  const q = new URLSearchParams({
    path: projectPath,
    client_id: clientId,
    document_client_id: documentClientId(),
    role: "viewer",
    label: HOST_SESSION_LABEL,
  });
  const tok = getSessionToken();
  if (tok) {
    q.set("token", tok);
  }
  return `${proto}://${window.location.host}/api/host/ws?${q.toString()}`;
}

export function useHostSync(
  projectPath: string,
  applyAgentSession: (state: SessionState) => void,
  buildViewerSnapshot: () => ViewerSessionSnapshot,
  suppressPublish: boolean,
  lastAppliedRevision: number,
  lastAppliedCommandId: string | null,
  isPlaying: boolean,
  publishKey: string,
  enabled = true,
): void {
  const projectEpoch = useDawStore((state) => state.projectEpoch);
  const clientIdRef = useRef(documentClientId());
  const sendRef = useRef<WsSender | null>(null);
  const [wsReady, setWsReady] = useState(false);
  const cursorRef = useRef<{ epoch: number; value: AppliedCursor }>({
    epoch: projectEpoch,
    value: { serverSeq: lastAppliedRevision, commandId: lastAppliedCommandId },
  });
  const applySession = useStableCallback(applyAgentSession);
  const remoteSessionRef = useRef<SessionState | null>(null);

  // Layout, not passive: the epoch reset must land before the socket effect
  // below and before any frame handler reads the cursor.
  useLayoutEffect(() => {
    if (cursorRef.current.epoch !== projectEpoch) {
      cursorRef.current = {
        epoch: projectEpoch,
        value: { serverSeq: 0, commandId: null },
      };
    }
    cursorRef.current.value = {
      serverSeq: Math.max(
        cursorRef.current.value.serverSeq,
        lastAppliedRevision,
      ),
      commandId: lastAppliedCommandId,
    };
  });

  const viewerStateWaitRef = useRef<ViewerStateWait>({ timers: [] });

  useEffect(() => {
    if (!enabled) {
      return;
    }
    useDawStore.getState().setLocalClientId(clientIdRef.current);
  }, [enabled, projectEpoch]);

  const applyRemote = useStableCallback(
    (
      state: SessionState,
      commandType?: string | null,
      commandClientId?: string | null,
    ) => {
      const { apply, next } = shouldApplyRemote(
        state,
        cursorRef.current.value,
        {
          commandType,
          localPlaying: isPlaying,
          localClientId: clientIdRef.current,
          commandClientId,
        },
      );
      if (!apply) {
        cursorRef.current.value = {
          serverSeq: Math.max(
            next.serverSeq,
            cursorRef.current.value.serverSeq,
          ),
          commandId: next.commandId,
        };
        return;
      }
      cursorRef.current.value = next;
      applySession(state);
    },
  );

  const shouldHandleSession = useStableCallback(
    (msg: SessionWireMsg, snapshot: SessionState) =>
      shouldHandleWsMessage(
        { type: msg.type, command: msg.command, snapshot },
        cursorRef.current.value,
        { localPlaying: isPlaying, localClientId: clientIdRef.current },
      ),
  );

  const viewerSnapshot = (): ViewerSessionSnapshot => ({
    ...buildViewerSnapshot(),
    client_id: clientIdRef.current,
    label: HOST_SESSION_LABEL,
  });

  const publishOverHttp = useEffectEvent(async () => {
    if (
      suppressPublish ||
      !enabled ||
      !projectPath ||
      isHostMoveFenced(projectPath)
    ) {
      return;
    }
    const scope = activateDocumentScope(projectPath);
    const written = await postSessionState(projectPath, viewerSnapshot());
    if (isCurrentDocumentScope(scope)) {
      const held = remoteSessionRef.current;
      if (!held || written.server_seq >= held.server_seq) {
        remoteSessionRef.current = written;
      }
      cursorRef.current.value = advanceCursorIfNewer(
        cursorRef.current.value,
        written,
      );
    }
  });

  const fallBackToHttp = useEffectEvent(() => {
    stopViewerStateWait(viewerStateWaitRef.current);
    void publishOverHttp().catch(() => {});
  });

  useEffect(() => {
    if (!enabled || !projectPath) {
      return;
    }
    remoteSessionRef.current = null;
    const scope = activateDocumentScope(projectPath);
    const viewerStateWait = viewerStateWaitRef.current;
    const drain = () => requestHostDrainLazy(projectPath);
    let cancelled = false;
    let sessionResyncInFlight = false;
    let sessionResyncTargetSeq = 0;
    let pendingAgentResync: SessionWireMsg | null = null;
    let sessionResyncRetry: number | null = null;
    const rosterRequester = createRosterRequester((frame) =>
      sendRef.current?.(frame),
    );

    const requestSessionResync = (gap?: SessionWireMsg) => {
      if (gap) {
        sessionResyncTargetSeq = Math.max(
          sessionResyncTargetSeq,
          Number(gap.server_seq ?? gap.snapshot?.server_seq ?? 0),
          cursorRef.current.value.serverSeq,
        );
        const role =
          gap.command?.role ?? gap.snapshot?.last_role ?? gap.snapshot?.origin;
        if (role === "agent" || gap.snapshot?.origin === "agent") {
          pendingAgentResync = gap;
        }
      }
      if (sessionResyncInFlight || sessionResyncTargetSeq <= 0) return;
      sessionResyncInFlight = true;
      let retryBehindTarget = false;
      void loadSessionState(projectPath)
        .then((snapshot) => {
          if (!snapshot || cancelled || !isCurrentDocumentScope(scope)) return;
          sessionResyncTargetSeq = Math.max(
            sessionResyncTargetSeq,
            cursorRef.current.value.serverSeq,
          );
          if (snapshot.server_seq < sessionResyncTargetSeq) {
            retryBehindTarget = true;
            return;
          }
          const held = remoteSessionRef.current;
          if (
            snapshot.server_seq >= cursorRef.current.value.serverSeq &&
            (!held || snapshot.server_seq >= held.server_seq)
          ) {
            remoteSessionRef.current = snapshot;
          }
          if (snapshot.server_seq >= cursorRef.current.value.serverSeq) {
            const authority = pendingAgentResync;
            const state = authority?.snapshot
              ? withAgentAppliedAuthority(
                  snapshot,
                  authority.snapshot,
                  authority.command,
                )
              : snapshot;
            applyRemote(
              state,
              authority?.command?.type,
              authority?.command?.client_id ?? state.last_client_id,
            );
            sessionResyncTargetSeq = 0;
            pendingAgentResync = null;
          }
        })
        .catch(() => undefined)
        .finally(() => {
          sessionResyncInFlight = false;
          if (retryBehindTarget && !cancelled) {
            sessionResyncRetry = window.setTimeout(() => {
              sessionResyncRetry = null;
              requestSessionResync();
            }, 100);
          }
        });
    };

    const handleSessionFrame = (msg: SessionWireMsg) => {
      if (cancelled || !isCurrentDocumentScope(scope)) {
        return;
      }
      if (handlePresenceWsFrame(msg, rosterRequester)) {
        return;
      }
      if (msg.type === "ReviewApprovalChanged") {
        noteLiveApprovalChanged(projectPath);
        return;
      }
      if (
        msg.type === "Error" &&
        (msg.code === "invalid_viewer_state" ||
          msg.code === "viewer_state_failed")
      ) {
        fallBackToHttp();
        return;
      }
      if (
        (msg.type === "Snapshot" ||
          msg.type === "Applied" ||
          msg.type === "Echo") &&
        msg.snapshot
      ) {
        const patch = msg.snapshot;
        if (msg.type === "Snapshot") {
          const snap = patch as SessionState;
          const held = remoteSessionRef.current;
          if (
            snap.server_seq >= cursorRef.current.value.serverSeq &&
            (!held || snap.server_seq >= held.server_seq)
          ) {
            remoteSessionRef.current = snap;
          }
          if (
            cursorRef.current.value.serverSeq === 0 &&
            remoteSessionRef.current === snap
          ) {
            const { apply, next, state } = baselineFromSnapshot(
              snap,
              cursorRef.current.value,
            );
            if (apply) applySession(state);
            cursorRef.current.value = next;
          }
          return;
        }

        const isDurableDelta =
          msg.type === "Applied" ||
          (msg.type === "Echo" && msg.prev_seq !== undefined);
        let snap = patch as SessionState;
        if (isDurableDelta) {
          const held = remoteSessionRef.current;
          const serverSeq = Number(msg.server_seq ?? patch.server_seq ?? 0);
          if (
            sessionAppliedHasGap(
              held?.server_seq ?? null,
              msg.prev_seq,
              serverSeq,
            )
          ) {
            requestSessionResync(msg);
            return;
          }
          if (!held || serverSeq < held.server_seq) return;
          snap = mergeSessionAppliedDelta(held, patch);
          remoteSessionRef.current = snap;
        } else {
          const full = patch as SessionState;
          const held = remoteSessionRef.current;
          if (
            full.server_seq >= cursorRef.current.value.serverSeq &&
            (!held || full.server_seq >= held.server_seq)
          ) {
            remoteSessionRef.current = full;
          }
          snap = remoteSessionRef.current ?? full;
        }
        if (shouldHandleSession(msg, snap)) {
          applyRemote(
            snap,
            msg.command?.type,
            msg.command?.client_id ?? snap.last_client_id,
          );
        } else {
          cursorRef.current.value = advanceCursorIfNewer(
            cursorRef.current.value,
            snap,
          );
        }
      }
    };

    const initialized = new Set<"session" | "document">();
    const noteInitialized = (
      plane: "session" | "document",
      ctx: PlaneSocketContext,
    ) => {
      initialized.add(plane);
      if (initialized.size === 2) ctx.markHealthy();
    };
    const socket = openPlaneSocket<HostWireMsg>({
      url: () => wsUrl(projectPath, clientIdRef.current),
      isActive: () => isCurrentDocumentScope(scope),
      prepare: () => !cancelled && isCurrentDocumentScope(scope),
      onOpen: (ctx) => {
        initialized.clear();
        drain();
        sendRef.current = ctx.send;
        bindRecordHostSend(ctx.send);
        setWsReady(true);
        useRecordHostStore.getState().setConnected(true);
      },
      onReceive: (msg) => {
        if (msg.plane !== "session") return;
        applyServerClock(msg.server_time_ns ?? msg.snapshot?.server_time_ns);
        if (
          msg.type === "Echo" &&
          msg.snapshot &&
          msg.command?.type === "ViewerState" &&
          msg.command.client_id === clientIdRef.current
        ) {
          const oldest = viewerStateWait.timers.shift();
          if (oldest !== undefined) window.clearTimeout(oldest);
        }
      },
      planes: {
        session: {
          coalesceKey: (msg) =>
            msg.type === "Presence" &&
            "clients" in msg &&
            Array.isArray(msg.clients)
              ? "host:presence"
              : undefined,
          handle: (msg, ctx) => {
            if (msg.plane !== "session") return;
            handleSessionFrame(msg);
            if (msg.type === "Snapshot" && msg.snapshot)
              noteInitialized("session", ctx);
          },
        },
        document: {
          accepts: (msg) =>
            msg.plane === "document" &&
            Boolean(msg.snapshot) &&
            (msg.type === "Snapshot" || msg.type === "Applied"),
          handle: (msg, ctx) => {
            if (msg.plane !== "document") return;
            const snap = msg.snapshot;
            if (!snap) return;
            applyDocumentSnapshot(snap, {
              scope,
              commandClientId: msg.command?.client_id,
              commandType: msg.command?.type,
            });
            if (msg.command?.command_id) {
              retireCommandDraft(msg.command.command_id, snap.server_seq);
              refreshDocumentDisplay();
            }
            if (
              msg.type === "Snapshot" &&
              documentAuthority.phase.kind === "ready" &&
              !snap.resync
            )
              noteInitialized("document", ctx);
          },
        },
        record: {
          handle: (msg, ctx) => {
            if (msg.plane !== "record") return;
            if (isInviteKeysRequest(msg)) {
              void answerInviteKeysRequest(msg, ctx.send);
              return;
            }
            if (msg.type === "Error" && msg.code === "record_attach_failed") {
              useRecordHostStore.getState().setRecordAttachFailed(true);
              return;
            }
            if (isRecordSignal(msg)) emitRecordSignal(msg);
            else if (isRecordLiveFrame(msg)) emitRecordLive(msg);
            else if (isRecordE2ee(msg)) emitRecordE2ee(msg);
            else if (msg.type === "Snapshot" && msg.snapshot === null) {
              useRecordHostStore.getState().settleRecord();
            } else if (msg.snapshot) {
              const snapshot = msg.snapshot;
              flushSync(() =>
                useRecordHostStore.getState().setSnapshot(snapshot),
              );
            }
          },
        },
      },
      onClose: () => {
        sendRef.current = null;
        useDawStore.getState().setSessionRosterOffline();
        stopViewerStateWait(viewerStateWait);
        bindRecordHostSend(null);
        setWsReady(false);
        useRecordHostStore.getState().setConnected(false);
      },
    });
    const onOnline = () => drain();
    window.addEventListener("online", onOnline);
    const drainTimer = window.setInterval(drain, SANITY_POLL_MS);
    return () => {
      window.removeEventListener("online", onOnline);
      window.clearInterval(drainTimer);
      cancelled = true;
      bindRecordHostSend(null);
      socket.stop();
      sendRef.current = null;
      rosterRequester.dispose();
      stopViewerStateWait(viewerStateWait);
      if (sessionResyncRetry != null) {
        window.clearTimeout(sessionResyncRetry);
      }
      setWsReady(false);
      useRecordHostStore.getState().resetConnection();
    };
  }, [
    projectPath,
    enabled,
    projectEpoch,
    applyRemote,
    applySession,
    shouldHandleSession,
  ]);

  const sendPresence = useCallback((frame: Record<string, unknown>) => {
    sendRef.current?.(frame);
  }, []);
  usePresencePublisher(wsReady ? sendPresence : null, HOST_SESSION_LABEL);
  useFileMetaPoll(
    enabled && Boolean(projectPath),
    () =>
      isHostMoveFenced(projectPath)
        ? Promise.resolve({ mtime_ns: 0, exists: false })
        : loadSessionMeta(projectPath),
    async (meta) => {
      const scope = activateDocumentScope(projectPath);
      if (sessionPollAlreadyApplied(meta.server_seq, cursorRef.current.value)) {
        return;
      }
      const state = await loadSessionState(projectPath);
      if (state && isCurrentDocumentScope(scope)) {
        remoteSessionRef.current = state;
        const { value } = cursorRef.current;
        applyRemote(
          value.serverSeq === 0
            ? baselineFromSnapshot(state, value).state
            : state,
        );
      }
    },
    SANITY_POLL_MS,
    `${projectPath}\0${projectEpoch}`,
  );

  const publish = useEffectEvent(async () => {
    if (
      suppressPublish ||
      !enabled ||
      !projectPath ||
      isHostMoveFenced(projectPath)
    ) {
      return;
    }
    if (
      sendRef.current?.({ type: "ViewerState", snapshot: viewerSnapshot() })
    ) {
      viewerStateWaitRef.current.timers.push(
        window.setTimeout(() => fallBackToHttp(), VIEWER_STATE_ECHO_TIMEOUT_MS),
      );
      return;
    }
    await publishOverHttp();
  });

  useEffect(() => {
    if (!enabled || !projectPath || suppressPublish) {
      stopViewerStateWait(viewerStateWaitRef.current);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          if (!cancelled) {
            await publish();
          }
        } catch {}
      })();
    }, DISCRETE_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [projectPath, suppressPublish, publishKey, enabled, wsReady]);

  useEffect(() => {
    if (!enabled || !projectPath || suppressPublish || !isPlaying || wsReady) {
      return;
    }
    let cancelled = false;
    const id = window.setInterval(() => {
      void (async () => {
        try {
          if (!cancelled) {
            await publish();
          }
        } catch {}
      })();
    }, PLAYHEAD_HEARTBEAT_MS);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, [projectPath, suppressPublish, isPlaying, enabled, wsReady]);
}
