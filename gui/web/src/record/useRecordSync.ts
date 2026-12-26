import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import { applyServerClock } from "../presence/clock";
import {
  clearRecordParticipant,
  loadRecordParticipant,
  saveRecordParticipant,
} from "../services/offlineQueue/offlineStore";
import type { WsSender } from "../session/wsSend";
import {
  openPlaneSocket,
  type PlaneSocketContext,
  SILENT_CLOSE_CODE,
} from "../sync/planeSocket";
import { documentClientId } from "../utils/documentClient";
import { nextSeq } from "../utils/monotonicSeq";
import { useStableCallback } from "../utils/useStableCallback";
import { isTerminalWsClose } from "../utils/wsClose";
import { emitRecordE2ee, isRecordE2ee } from "./monitor/e2eeBus";
import { emitRecordLive, isRecordLiveFrame } from "./monitor/liveBus";
import { isLiveRefusal } from "./monitor/liveChannel";
import { emitRecordSignal, isRecordSignal } from "./monitor/signalBus";
import { rememberRemoval, stampLease } from "./participantLease";
import { type RecordSnapshot, shouldApplyRecordSnapshot } from "./types";

/**
 * What a record socket does. `watch` only looks at the room (a producer link
 * before Join), `join` is in it, `off` has no socket.
 */
export type RecordSocketMode = "off" | "watch" | "join";

function recordWsUrl(
  token: string,
  clientId: string,
  name: string,
  mode: RecordSocketMode,
): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  const q = new URLSearchParams(
    mode === "watch"
      ? { client_id: clientId, observe: "1" }
      : { client_id: clientId, name },
  );
  return `${proto}://${window.location.host}/api/rec/${encodeURIComponent(token)}/ws?${q.toString()}`;
}

function seqStorageKey(token: string): string {
  return `record:${token}:client_seq`;
}

function nextRecordClientSeq(token: string): number {
  return nextSeq(seqStorageKey(token));
}

/** A lease or identity hiccup the server expects the client to retry almost at once. */
const RECORD_QUICK_RETRY_MS = 250;
/** Close code for a chosen Leave; the server's `RECORD_LEFT_CLOSE_CODE` must match. */
export const RECORD_LEFT_CLOSE_CODE = 4100;

type RecordMsg = {
  server_time_ns?: number;
  type?: string;
  plane?: string;
  code?: string;
  detail?: string;
  participant_id?: string;
  lease?: string;
  snapshot?: RecordSnapshot;
};

/** Guest was removed (or forbidden before joining); GuestRoomApp shows "Recording access ended". */
export const RECORD_ACCESS_REMOVED = "access_removed";

export type RemovedSeat = { participantId: string; lease: string };
/** Removed participant's invite link is closed to new identities; GuestRoomApp shows "Invite link closed". */
export const RECORD_INVITE_CLOSED = "invite_closed";

/** Record errors after which the hook stops reconnecting and GuestRoomApp shows an ended screen. */
export const RECORD_ACCESS_ENDED_REASONS = [
  RECORD_ACCESS_REMOVED,
  RECORD_INVITE_CLOSED,
] as const;
export type RecordAccessEndedReason =
  (typeof RECORD_ACCESS_ENDED_REASONS)[number];

export function isRecordAccessEnded(
  error: string | null,
): error is RecordAccessEndedReason {
  return (RECORD_ACCESS_ENDED_REASONS as readonly string[]).includes(
    error ?? "",
  );
}

export const RECORD_ROOM_FULL = "room_full";

const RECORD_SYNC_ERROR_COPY = new Map<string, string>([
  ["forbidden", "The host's room doesn't allow that action."],
  ["invalid_state", "That isn't possible in the room's current state."],
  ["rate_limited", "Too many requests. Wait a moment and try again."],
  ["join_first", "Still joining the room. Try again in a moment."],
  ["malformed", "The room sent a message this page couldn't read."],
]);
export const RECORD_SYNC_ERROR_FALLBACK_COPY =
  "The record room reported a problem.";

function isTerminalRecordError(error: string): boolean {
  return error === RECORD_ROOM_FULL || isRecordAccessEnded(error);
}

type RecordFailure = Readonly<{ code: string }>;

/** A terminal error keeps its screen: a later non-terminal code or a dismiss cannot replace it. */
function keepTerminalRecordFailure(
  current: RecordFailure | null,
  next: RecordFailure | null,
): RecordFailure | null {
  return current !== null && isTerminalRecordError(current.code)
    ? current
    : next;
}

/** Guest-facing copy for a non-terminal record error; null when none applies or a terminal screen owns it. */
export function recordSyncErrorCopy(error: string | null): string | null {
  if (error === null || isTerminalRecordError(error)) {
    return null;
  }
  return RECORD_SYNC_ERROR_COPY.get(error) ?? RECORD_SYNC_ERROR_FALLBACK_COPY;
}

/**
 * `displayName` is the name the person chose, or "" before they choose one; until then
 * the room hears `standIn` marked as a placeholder, so a returning person keeps the
 * name the room already holds for them.
 */
export function useRecordSync(
  token: string,
  displayName: string,
  requestedMode: RecordSocketMode = "join",
  standIn = "Guest",
) {
  const [snapshot, setSnapshot] = useState<RecordSnapshot | null>(null);
  const [failure, setFailure] = useState<RecordFailure | null>(null);
  const error = failure?.code ?? null;
  const [connected, setConnected] = useState(false);
  const [linked, setLinked] = useState(false);
  const [relinks, setRelinks] = useState(0);
  const [echoed, setEchoed] = useState(false);
  const [meId, setMeId] = useState<string | null>(null);
  const [lease, setLease] = useState<string | null>(null);
  const [removedSeat, setRemovedSeat] = useState<RemovedSeat | null>(null);
  const [removedByHost, setRemovedByHost] = useState(false);
  const [counted, setCounted] = useState(false);
  const sendRef = useRef<WsSender | null>(null);
  const clientIdRef = useRef(documentClientId());
  const currentName = useStableCallback(() => {
    const typed = displayName.trim();
    return { name: typed || standIn, placeholder: !typed };
  });
  const skipLeaseRef = useRef(false);
  const cachedRef = useRef<
    Awaited<ReturnType<typeof loadRecordParticipant>> | undefined
  >(undefined);
  const joinSentRef = useRef(false);
  const seatSocketRef = useRef(false);
  const keepErrorOnOpenRef = useRef(false);
  const phaseRef = useRef<"idle" | "connecting" | "open" | "backoff">("idle");
  const [restart, setRestart] = useState(0);
  const mode =
    error !== null && isTerminalRecordError(error) ? "off" : requestedMode;
  const modeRef = useRef(mode);
  useInsertionEffect(() => {
    modeRef.current = mode;
  }, [mode]);

  const send = useCallback(
    (
      commandType: string,
      payload: Record<string, unknown> = {},
      commandId?: string,
    ) => {
      const sender = sendRef.current;
      if (!sender) {
        return false;
      }
      const frame: Record<string, unknown> = {
        type: "Record",
        command_type: commandType,
        payload,
        client_seq: nextRecordClientSeq(token),
      };
      if (commandId) {
        frame.command_id = commandId;
      }
      return sender(frame);
    },
    [token],
  );

  const sendJoin = useCallback(() => {
    const sender = sendRef.current;
    if (!sender || joinSentRef.current) {
      return;
    }
    joinSentRef.current = true;
    const cached = cachedRef.current;
    const hello = currentName();
    const payload: Record<string, unknown> = { display_name: hello.name };
    if (hello.placeholder) {
      payload.placeholder = true;
    }
    if (cached?.participant_id && cached.lease) {
      payload.participant_id = cached.participant_id;
      payload.lease = cached.lease;
    }
    sender({
      type: "Record",
      command_type: "Join",
      payload,
      client_seq: nextRecordClientSeq(token),
    });
  }, [token, currentName]);

  const active = mode !== "off";
  useEffect(() => {
    if (!active) {
      return;
    }
    let heartbeat: number | null = null;
    let joined = false;
    // stays true across reconnects, so a Leave pressed mid-reconnect still closes with the Leave code
    let everJoined = false;
    let openedWatching = false;
    let accessEnded = false;
    let lookRefused = false;
    let replacingSilent = false;
    seatSocketRef.current = false;
    const lookWithSavedPlace = () =>
      !joined && openedWatching && Boolean(cachedRef.current?.lease);
    phaseRef.current = "connecting";
    joinSentRef.current = false;
    const endAccess = (
      reason: RecordAccessEndedReason,
      ctx?: PlaneSocketContext,
    ) => {
      accessEnded = true;
      const saved = cachedRef.current;
      if (reason === RECORD_ACCESS_REMOVED && saved?.lease) {
        setRemovedSeat({
          participantId: saved.participant_id,
          lease: saved.lease,
        });
      }
      setFailure({ code: reason });
      ctx?.close();
    };
    const stopHeartbeat = () => {
      if (heartbeat !== null) {
        window.clearInterval(heartbeat);
        heartbeat = null;
      }
    };
    const startHeartbeat = () => {
      stopHeartbeat();
      heartbeat = window.setInterval(() => {
        sendRef.current?.({
          type: "Record",
          command_type: "Heartbeat",
          payload: {},
          client_seq: nextRecordClientSeq(token),
        });
      }, 5000);
    };

    const socket = openPlaneSocket<RecordMsg>({
      url: () => {
        openedWatching = modeRef.current === "watch";
        seatSocketRef.current = !openedWatching;
        return recordWsUrl(
          token,
          clientIdRef.current,
          currentName().name,
          modeRef.current,
        );
      },
      prepare: async () => {
        phaseRef.current = "connecting";
        cachedRef.current = skipLeaseRef.current
          ? undefined
          : await loadRecordParticipant(token);
        joined = false;
        return !accessEnded;
      },
      onOpen: (ctx) => {
        sendRef.current = ctx.send;
        phaseRef.current = "open";
        setLinked(true);
        joinSentRef.current = false;
        setEchoed(false);
        if (keepErrorOnOpenRef.current) {
          keepErrorOnOpenRef.current = false;
        } else {
          setFailure(null);
        }
        if (modeRef.current === "join") {
          sendJoin();
        }
      },
      liveness: {
        isBeat: (msg) => msg.type === "Keepalive",
        onLive: () => setConnected(true),
        onQuiet: () => setConnected(false),
      },
      onReceive: (msg) => applyServerClock(msg.snapshot?.server_time_ns),
      onMalformed: () =>
        setFailure((current) =>
          keepTerminalRecordFailure(current, { code: "malformed" }),
        ),
      fallback: {
        immediate: true,
        handle: (msg, ctx) => {
          if (isRecordSignal(msg)) {
            emitRecordSignal(msg);
            return;
          }
          if (isRecordLiveFrame(msg)) {
            emitRecordLive(msg);
            return;
          }
          if (isRecordE2ee(msg)) {
            emitRecordE2ee(msg);
            return;
          }
          if (msg.type === "Error") {
            // A refused `Live` request also fails at once; the error below still shows.
            if (isLiveRefusal(msg)) emitRecordLive(msg);
            if (msg.code === "lease_in_use") {
              ctx.retryIn(RECORD_QUICK_RETRY_MS);
              ctx.close();
              return;
            }
            if (msg.code === "invalid_lease" && !joined) {
              skipLeaseRef.current = true;
              ctx.retryIn(RECORD_QUICK_RETRY_MS);
              void clearRecordParticipant(token).then(
                () => ctx.close(),
                () => ctx.close(),
              );
              return;
            }
            if (msg.code === RECORD_INVITE_CLOSED) {
              if (lookWithSavedPlace()) {
                return;
              }
              endAccess(RECORD_INVITE_CLOSED, ctx);
              return;
            }
            if (msg.code === "participant_removed") {
              setRemovedByHost(true);
              void rememberRemoval(token);
              endAccess(RECORD_ACCESS_REMOVED, ctx);
              return;
            }
            if (msg.code === "forbidden") {
              if (!joined) {
                endAccess(RECORD_ACCESS_REMOVED, ctx);
              } else {
                setFailure((current) =>
                  keepTerminalRecordFailure(current, { code: "forbidden" }),
                );
              }
              return;
            }
            const code = msg.code || msg.detail || "error";
            setFailure((current) =>
              keepTerminalRecordFailure(current, { code }),
            );
            return;
          }
          if (msg.type === "Echo" && msg.participant_id && msg.lease) {
            joined = true;
            everJoined = true;
            setEchoed(true);
            seatSocketRef.current = false;
            if (replacingSilent) {
              replacingSilent = false;
              setRelinks((n) => n + 1);
            }
            ctx.markHealthy();
            startHeartbeat();
            skipLeaseRef.current = false;
            setMeId(msg.participant_id);
            setLease(msg.lease);
            const stamped = stampLease(
              cachedRef.current,
              { participant_id: msg.participant_id, lease: msg.lease },
              Date.now(),
            );
            cachedRef.current = stamped;
            void saveRecordParticipant(token, stamped);
          }
          if (msg.snapshot) {
            setCounted(true);
            if (modeRef.current === "watch") {
              ctx.markHealthy();
            }
            const incoming = msg.snapshot;
            setSnapshot((current) =>
              shouldApplyRecordSnapshot(incoming, current) ? incoming : current,
            );
          }
        },
      },
      onClose: (event, ctx) => {
        phaseRef.current = "backoff";
        replacingSilent = event.code === SILENT_CLOSE_CODE;
        if (!replacingSilent) {
          setLinked(false);
        }
        setCounted(false);
        setConnected(false);
        setEchoed(false);
        sendRef.current = null;
        stopHeartbeat();
        if (!joined && modeRef.current === "watch") {
          setSnapshot(null);
        }
        if (!joined && openedWatching && modeRef.current === "join") {
          ctx.retryIn(RECORD_QUICK_RETRY_MS);
        }
        if (isTerminalWsClose(event.code) && !accessEnded) {
          if (lookWithSavedPlace()) {
            lookRefused = modeRef.current === "watch";
          } else {
            endAccess(RECORD_ACCESS_REMOVED);
          }
        }
      },
      shouldReconnect: () => !accessEnded && !lookRefused,
    });
    return () => {
      // A person who joined on this effect and turned the room off chose to leave: the server shows
      // them Left at once instead of holding their tile as Reconnecting….
      if (everJoined && modeRef.current === "off") {
        socket.stop(RECORD_LEFT_CLOSE_CODE, "left");
      } else {
        socket.stop();
      }
      stopHeartbeat();
      phaseRef.current = "idle";
      setCounted(false);
      setConnected(false);
      setLinked(false);
      setEchoed(false);
      sendRef.current = null;
      if (!everJoined && modeRef.current === "off") {
        setSnapshot(null);
      }
    };
  }, [token, active, currentName, sendJoin, restart]);

  useEffect(() => {
    if (mode !== "join") {
      joinSentRef.current = false;
      if (mode === "watch" && seatSocketRef.current) {
        seatSocketRef.current = false;
        keepErrorOnOpenRef.current = true;
        setSnapshot(null);
        setRestart((n) => n + 1);
      }
      return;
    }
    if (phaseRef.current === "open") {
      sendJoin();
    } else if (phaseRef.current === "backoff") {
      setRestart((n) => n + 1);
    }
  }, [mode, sendJoin]);

  const clearError = useCallback(() => {
    setFailure((current) => keepTerminalRecordFailure(current, null));
  }, []);

  const me =
    snapshot?.participants.find((p) => p.participant_id === meId) ?? null;
  return {
    snapshot,
    me,
    send,
    error,
    failure,
    clearError,
    connected,
    linked,
    relinks,
    echoed,
    lease,
    removedSeat,
    removedByHost,
    counted,
    socketMode: mode,
  };
}
