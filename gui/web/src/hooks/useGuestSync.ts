import { useCallback, useEffect, useRef, useState } from "react";
import { loadProjectMeta, reportLinkDoubt } from "../api";
import { loadDocumentState } from "../api/project";
import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import {
  activateDocumentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import {
  currentDocumentSeq,
  pollSnapshotAlreadyApplied,
} from "../document/cursor";
import type { DocumentSnapshot } from "../document/projectPatch";
import { applyServerClock } from "../presence/clock";
import {
  handlePresenceWsFrame,
  type PresenceCarryingFrame,
} from "../presence/presenceFrames";
import { usePresencePublisher } from "../presence/usePresencePublisher";
import {
  loadCommandQueue,
  mergeOfflineSnapshot,
} from "../services/offlineQueue/offlineStore";
import { requestGuestDrainLazy } from "../services/offlineQueue/requestDrainLazy";
import {
  mergeSessionAppliedDelta,
  type SessionAppliedDelta,
  sessionAppliedHasGap,
  withAgentAppliedAuthority,
} from "../session/appliedDelta";
import { createRosterRequester } from "../session/rosterRequest";
import type { WsSender } from "../session/wsSend";
import { shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { editHoldOf, onEditHoldChange } from "../state/editHold";
import {
  noteReviewAnswer,
  subscribeHostBack,
  watchHostReach,
} from "../state/hostReach";
import { noteLiveApprovalChanged } from "../state/liveApprovalSync";
import { noteGuestWsState } from "../state/liveReviewSync";
import { loadOutbox, setOutboxDrainRequester } from "../state/outboxStore";
import { reportStorageFailure, reportStorageOk } from "../state/storageHealth";
import { SANITY_POLL_MS } from "../state/syncCadence";
import { openPlaneSocket, type PlaneSocketContext } from "../sync/planeSocket";
import type { ProjectView, TimelineComment } from "../types/project";
import type { SessionState } from "../types/session";
import { sessionDisplayName } from "../utils/commentAuthor";
import { documentClientId } from "../utils/documentClient";
import { createFallbackPoll } from "../utils/fallbackPoll";
import {
  type GuestProgressEvent,
  guestProgressToJob,
} from "../utils/guestProgress";
import { rememberSharingPaused } from "../utils/pausedShares";
import { useStableCallback } from "../utils/useStableCallback";
import { isTerminalWsClose } from "../utils/wsClose";

/** A device that will not keep the copy is said once, not on every poll. */
function keepSavedCopy(token: string, project: ProjectView): void {
  void mergeOfflineSnapshot(token, { project }).then(
    (written) => {
      if (written) reportStorageOk("snapshot");
    },
    (error: unknown) => reportStorageFailure("snapshot", error),
  );
}

function guestWsUrl(token: string, clientId: string): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  const q = new URLSearchParams({
    client_id: clientId,
    name: sessionDisplayName("guest"),
  });
  return `${proto}://${window.location.host}/api/review/${encodeURIComponent(token)}/daw/ws?${q.toString()}`;
}

type GuestMsg = PresenceCarryingFrame & {
  type?: string;
  plane?: string;
  server_time_ns?: number;
  server_seq?: number;
  sharing_paused?: boolean;
  paused_at?: string | null;
  client_id?: string;
  prev_seq?: number;
  command?: {
    role?: string;
    type?: string;
    client_id?: string;
    command_id?: string;
  };
  snapshot?: SessionAppliedDelta & {
    server_seq?: number;
    comments?: TimelineComment[];
    project?: ProjectView;
  };
};

/**
 * Socket-down-only fallback: until the guest socket first opens and while it
 * is down this poll is the guest's only feed, so it stays fast. It is
 * deliberately not on `SANITY_POLL_MS`; while the socket is live the guest
 * runs `useProjectPoll` on the 30 s sanity cadence instead (#662).
 */
const FALLBACK_POLL_MS = 1500;

/**
 * Guest dual-plane WS: session + document fanout; guests may send Presence frames.
 * Until the socket first opens and whenever it is down, an HTTP project poll keeps
 * document state fresh.
 * Returns whether the guest socket is currently open, so useGuestSyncAndProjectPoll
 * can run useProjectPoll only while it is live (useGuestSync polls on its own while
 * it is down), giving a guest one project poll at a time (#657).
 */
setOutboxDrainRequester(requestGuestDrainLazy);

export function useGuestSync(
  projectPath: string,
  applyAgentSession: (state: SessionState) => void,
  _setProject: (project: ProjectView) => void,
  enabled = true,
): boolean {
  const projectEpoch = useDawStore((state) => state.projectEpoch);
  const applySession = useStableCallback(applyAgentSession);
  const wsOpenRef = useRef(false);
  const [connectId] = useState(documentClientId);
  const clientIdRef = useRef(connectId);
  const pendingAgentRecoveryRef = useRef<GuestMsg | null>(null);
  const sendRef = useRef<WsSender | null>(null);
  const [wsReady, setWsReady] = useState(false);
  const guestName = sessionDisplayName("guest");

  useEffect(() => {
    const token = shareTokenFromKey(projectPath);
    if (!enabled || !token) {
      return;
    }
    let closed = false;
    const rosterRequester = createRosterRequester((frame) =>
      sendRef.current?.(frame),
    );
    const scope = activateDocumentScope(projectPath);
    pendingAgentRecoveryRef.current = null;
    wsOpenRef.current = false;

    const pollProject = () => {
      if (wsOpenRef.current || closed) {
        return;
      }
      void loadProjectMeta(projectPath)
        .then(async (meta) => {
          if (wsOpenRef.current || closed) {
            return;
          }
          if (
            pollSnapshotAlreadyApplied(meta) ||
            ((meta.server_seq ?? 0) > 0 &&
              (meta.server_seq ?? 0) < currentDocumentSeq())
          )
            return;
          const snapshot = await loadDocumentState(projectPath);
          if (wsOpenRef.current || closed || !isCurrentDocumentScope(scope))
            return;
          const next = applyDocumentSnapshot(snapshot, { scope });
          if (next) keepSavedCopy(token, next);
        })
        .catch(() => undefined);
    };

    const fallbackPoll = createFallbackPoll(pollProject, FALLBACK_POLL_MS);
    const startPoll = ({ immediate = true }: { immediate?: boolean } = {}) => {
      if (closed) {
        return;
      }
      fallbackPoll.start({ immediate });
    };
    const stopPoll = () => fallbackPoll.stop();

    let sessionSnapshot: SessionState | null = null;
    let sessionResyncing = false;
    let hadClose = false;
    const handleGuestFrame = (msg: GuestMsg, ctx: PlaneSocketContext) => {
      if (!isCurrentDocumentScope(scope)) {
        return;
      }
      if (handlePresenceWsFrame(msg, rosterRequester)) {
        return;
      }
      if (msg.type === "ReviewApprovalChanged") {
        noteLiveApprovalChanged(projectPath);
        return;
      }
      if (msg.plane === "document" && typeof msg.sharing_paused === "boolean") {
        rememberSharingPaused(token, msg.sharing_paused);
        if (msg.type === "SharePauseState") return;
      }
      if (msg.plane === "progress" || msg.type === "progress") {
        const job = guestProgressToJob(
          msg as GuestProgressEvent,
          useDawStore.getState().activityJob,
        );
        useDawStore.getState().setActivityJob(job);
        return;
      }
      if (msg.type !== "Applied" && msg.type !== "Snapshot") {
        return;
      }
      const snap = msg.snapshot;
      if (!snap) {
        return;
      }
      if (msg.plane === "session") {
        const seq = Number(snap.server_seq ?? msg.server_seq ?? 0);
        if (msg.type === "Snapshot") {
          const full = snap as SessionState;
          sessionSnapshot = full;
          sessionResyncing = false;
          const pendingAgent = pendingAgentRecoveryRef.current;
          const targetSeq = Number(
            pendingAgent?.server_seq ?? pendingAgent?.snapshot?.server_seq ?? 0,
          );
          if (pendingAgent && full.server_seq < targetSeq) {
            sessionResyncing = true;
            ctx.close(3000, "session snapshot behind gap");
            return;
          }
          const recovered = pendingAgent?.snapshot
            ? withAgentAppliedAuthority(
                full,
                pendingAgent.snapshot,
                pendingAgent.command,
              )
            : full;
          pendingAgentRecoveryRef.current = null;
          ctx.markHealthy();
          applySession(recovered);
          return;
        }
        if (msg.type !== "Applied") return;
        if (
          sessionAppliedHasGap(
            sessionSnapshot?.server_seq ?? null,
            msg.prev_seq,
            seq,
          )
        ) {
          if (!sessionResyncing) {
            sessionResyncing = true;
            const role = msg.command?.role ?? snap.last_role ?? snap.origin;
            if (role === "agent" || snap.origin === "agent") {
              pendingAgentRecoveryRef.current = msg;
            }
            ctx.close(3000, "session sequence gap");
          }
          return;
        }
        if (!sessionSnapshot || seq < sessionSnapshot.server_seq) return;
        const merged = mergeSessionAppliedDelta(sessionSnapshot, snap);
        if (
          seq === sessionSnapshot.server_seq &&
          merged.last_command_id === sessionSnapshot.last_command_id
        ) {
          return;
        }
        sessionSnapshot = merged;
        applySession(merged);
        return;
      }
      if (msg.plane === "document") {
        const next = applyDocumentSnapshot(snap as DocumentSnapshot, {
          scope,
        });
        if (next) keepSavedCopy(token, next);
      }
    };

    const socket = openPlaneSocket<GuestMsg>({
      url: () => guestWsUrl(token, connectId),
      isActive: () => isCurrentDocumentScope(scope),
      onOpen: (ctx) => {
        wsOpenRef.current = true;
        sendRef.current = ctx.send;
        if (hadClose) noteReviewAnswer(token);
        hadClose = false;
        noteGuestWsState(token, true);
        setWsReady(true);
        stopPoll();
        requestGuestDrainLazy(token);
      },
      onReceive: (msg) => {
        if (msg.server_time_ns || msg.snapshot?.server_time_ns) {
          applyServerClock(msg.server_time_ns ?? msg.snapshot?.server_time_ns);
        }
        if (
          msg.plane === "session" &&
          typeof msg.client_id === "string" &&
          msg.client_id &&
          clientIdRef.current !== msg.client_id
        ) {
          clientIdRef.current = msg.client_id;
          useDawStore.getState().setLocalClientId(msg.client_id);
        }
      },
      fallback: {
        handle: handleGuestFrame,
        coalesceKey: (msg) =>
          msg.type === "Presence" && Array.isArray(msg.clients)
            ? "guest:presence"
            : undefined,
      },
      onClose: (event) => {
        // The server closes with 4403 when the link was turned off; the page
        // only asks for one confirming check, it never ends on this alone.
        if (isTerminalWsClose(event.code)) reportLinkDoubt(token);
        if (event.code !== 3000) {
          hadClose = true;
          noteGuestWsState(token, false);
        }
        sessionSnapshot = null;
        sessionResyncing = false;
        useDawStore.getState().setSessionRosterOffline();
        wsOpenRef.current = false;
        sendRef.current = null;
        setWsReady(false);
        startPoll();
      },
    });
    // Until the socket first opens (onopen stops it), cover the handshake with the
    // fallback poll; no immediate tick, bootstrap just loaded the project (#657).
    startPoll({ immediate: false });
    const drain = () => requestGuestDrainLazy(token);
    window.addEventListener("online", drain);
    // An empty queue has nothing to send, and a drain would show Saving for it.
    const drainIfWaiting = () =>
      void Promise.all([loadCommandQueue(token), loadOutbox(token)]).then(
        ([queue, kept]) => {
          if (queue.length + kept.length > 0) drain();
        },
        () => drain(),
      );
    const offBack = subscribeHostBack((back) => {
      if (back === token) drainIfWaiting();
    });
    let hold = editHoldOf(token);
    const offHold = onEditHoldChange(() => {
      const was = hold;
      hold = editHoldOf(token);
      if (hold === null ? was !== null : was === "sign-in") drainIfWaiting();
    });
    const unwatch = watchHostReach();
    const drainTimer = window.setInterval(drain, SANITY_POLL_MS);
    return () => {
      closed = true;
      window.removeEventListener("online", drain);
      offBack();
      offHold();
      unwatch();
      window.clearInterval(drainTimer);
      stopPoll();
      socket.stop();
      wsOpenRef.current = false;
      sendRef.current = null;
      rosterRequester.dispose();
      noteGuestWsState(token, null);
      setWsReady(false);
    };
  }, [projectPath, enabled, projectEpoch, connectId, applySession]);

  const sendPresence = useCallback((frame: Record<string, unknown>) => {
    sendRef.current?.(frame);
  }, []);
  usePresencePublisher(wsReady ? sendPresence : null, guestName);
  return wsReady;
}
