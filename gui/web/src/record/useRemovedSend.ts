import { useCallback, useEffect, useRef, useState } from "react";
import { isPermanentRejection } from "../utils/apiError";
import type { ByteSink } from "./keeper/store";
import { lastUnsentVideoTake } from "./keeper/videoCopies";
import { openOpfsRoot } from "./keeper/videoKeeperWriterHelpers";
import { rememberRemoval } from "./participantLease";
import type { RecordSnapshot } from "./types";
import { guestRecordUploadTransport, isRemovedRefusal } from "./upload/http";
import { scanAllOriginKeepers } from "./upload/recovery";
import {
  type RemovedSendResult,
  sendRemovedRecording,
} from "./upload/removedSend";
import { createRemovedVideo } from "./upload/removedVideo";
import { guestVideoTransport } from "./upload/videoHttp";
import { createGuestVideoUploader } from "./upload/videoSegmentUpload";
import type { RemovedSeat } from "./useRecordSync";

const RETRY_MS = 4_000;
const CONFIRM_MS = 1_500;
const NO_PARTS: ReadonlySet<string> = new Set();

export type RemovedSendPhase =
  /** Nothing to send, or not yet known: the ended page reads as before. */
  | { kind: "none" }
  | { kind: "sending"; percent: number }
  | Extract<RemovedSendResult, { kind: "saved" | "unsent" }>
  /**
   * The host removed this guest and takes nothing more from this page.
   * `takes` says where this device's audio or unsent video is, null when
   * neither was found; `audio` that it holds audio; `unreadable` that its
   * storage could not be read, so what it holds is not known.
   */
  | {
      kind: "closed";
      refused: boolean;
      takes: RecordedTakes | null;
      audio: boolean;
      unreadable: boolean;
    };

export type RemovedSend = {
  phase: RemovedSendPhase;
  /** Where this device's recordings are, which a reloaded page learns only here. */
  found: RecordedTakes | null;
  retry: () => void;
};

type RecordedTakes = { sessionId: string; lastTakeIndex: number };

/**
 * Whether closing now would stop or strand the send. A saved copy covers only
 * the audio.
 */
export function removedSendAtRisk(
  phase: RemovedSendPhase,
  audioCopySaved: boolean,
): boolean {
  if (phase.kind === "sending") return true;
  return (
    phase.kind === "unsent" &&
    (phase.videoUnsent || (phase.audio && !audioCopySaved))
  );
}

/** Where this participant's audio or unsent video is on this device. */
async function takesOnDevice(
  sink: ByteSink,
  participantId: string,
): Promise<{
  takes: RecordedTakes | null;
  audio: boolean;
  unreadable: boolean;
}> {
  let unreadable = false;
  const unread = <T>(nothing: T) => {
    unreadable = true;
    return nothing;
  };
  const files = await scanAllOriginKeepers(sink).catch(() =>
    unread<Awaited<ReturnType<typeof scanAllOriginKeepers>>>([]),
  );
  const audio = files
    .filter((file) => file.participantId === participantId)
    .map(({ sessionId, takeIndex }) => ({ sessionId, takeIndex }));
  const video = await openOpfsRoot()
    .then((root) =>
      root
        ? lastUnsentVideoTake({
            root,
            participantId,
            locks: navigator.locks ?? null,
            signal: new AbortController().signal,
          })
        : null,
    )
    .catch(() => unread(null));
  const found = video ? [...audio, video] : audio;
  const sessionId = found.at(-1)?.sessionId;
  const takes = found.filter((entry) => entry.sessionId === sessionId);
  return {
    takes: sessionId
      ? {
          sessionId,
          lastTakeIndex: Math.max(...takes.map((entry) => entry.takeIndex)),
        }
      : null,
    audio: audio.length > 0,
    unreadable,
  };
}

/** The session and take of the last snapshot this page had. */
export function useLastSeenTake(
  snapshot: RecordSnapshot | null,
): RecordedTakes | null {
  const [seen, setSeen] = useState<RecordedTakes | null>(null);
  const sessionId = snapshot?.session_id;
  const takeIndex = snapshot?.take_index ?? -1;
  if (
    sessionId &&
    takeIndex >= 0 &&
    (seen?.sessionId !== sessionId || seen.lastTakeIndex !== takeIndex)
  ) {
    setSeen({ sessionId, lastTakeIndex: takeIndex });
  }
  return seen;
}

/**
 * Sends what a removed guest recorded before the removal, by itself, once
 * capture has settled. A failed pass is retried while the page stays open.
 */
export function useRemovedSend({
  token,
  seat,
  settled,
  sink,
  removedByHost,
}: {
  token: string;
  seat: RemovedSeat | null;
  /** The server said the host removed them, not only that access ended. */
  removedByHost: boolean;
  settled: boolean;
  sink: ByteSink | null;
}): RemovedSend {
  const [phase, setPhase] = useState<RemovedSendPhase>({ kind: "none" });
  const [found, setFound] = useState<RemovedSend["found"]>(null);
  const [run, setRun] = useState(0);
  /**
   * What this page's passes found on the device, kept across Try saving
   * again: a pass that fails before it looks says nothing new.
   */
  const seen = useRef({ key: "", audio: false, video: false });

  useEffect(() => {
    if (!seat || !settled || !sink) return;
    const key = `${token}\u0000${seat.participantId}`;
    if (seen.current.key !== key) {
      seen.current = { key, audio: false, video: false };
    }
    const known = seen.current;
    const abort = new AbortController();
    let timer: number | undefined;
    let running = false;
    let grantEnded = false;
    const transport = guestRecordUploadTransport(
      token,
      seat.participantId,
      seat.lease,
    );
    const video = createRemovedVideo({
      participantId: seat.participantId,
      uploader: createGuestVideoUploader(
        guestVideoTransport(token, () => seat),
      ),
      openRoot: () => openOpfsRoot(),
      locks: navigator.locks ?? null,
    });
    const again = (ms: number) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void pass(), ms);
    };
    const pass = async () => {
      if (running || abort.signal.aborted) return;
      running = true;
      let firstSentBytes: number | null = null;
      try {
        const result = await sendRemovedRecording({
          video,
          sink,
          transport,
          participantId: seat.participantId,
          signal: abort.signal,
          watch: {
            onFiles: ({
              hasVideo: withVideo,
              hasAudio: withAudio,
              ...next
            }) => {
              if (abort.signal.aborted || grantEnded) return;
              known.video ||= withVideo;
              known.audio ||= withAudio;
              setFound(next);
              setPhase((current) => {
                if (current.kind === "none") {
                  return { kind: "sending", percent: 0 };
                }
                if (current.kind !== "unsent") return current;
                const next = {
                  ...current,
                  videoUnsent: current.videoUnsent || withVideo,
                  audio: current.audio || withAudio,
                };
                return next.videoUnsent === current.videoUnsent &&
                  next.audio === current.audio
                  ? current
                  : next;
              });
            },
            onProgress: (sent, total) => {
              firstSentBytes ??= sent;
              const gotNewBytesThrough = sent > firstSentBytes;
              const percent = total > 0 ? Math.floor((sent * 100) / total) : 0;
              setPhase((current) =>
                current.kind === "unsent" && !gotNewBytesThrough
                  ? current
                  : { kind: "sending", percent },
              );
            },
          },
        });
        if (abort.signal.aborted) return;
        if (result.kind === "unsent") {
          // A finished pass knows better than what it saw on the way.
          known.audio = result.audio;
          known.video = result.videoUnsent;
        }
        if (result.kind === "pending") again(CONFIRM_MS);
        else setPhase(result);
        if (result.kind === "saved") {
          window.removeEventListener("online", online);
        }
      } catch (error) {
        if (abort.signal.aborted) return;
        if (isPermanentRejection(error)) {
          grantEnded = true;
          const refused = isRemovedRefusal(error);
          if (!refused && !removedByHost) {
            setPhase({ kind: "none" });
            return;
          }
          if (refused) void rememberRemoval(token, { refused });
          window.removeEventListener("online", online);
          const held = await takesOnDevice(sink, seat.participantId);
          if (!abort.signal.aborted) {
            setPhase({ kind: "closed", refused, ...held });
          }
          return;
        }
        setPhase((current) =>
          current.kind === "sending"
            ? {
                kind: "unsent",
                videoUnsent: known.video,
                videoHeld: NO_PARTS,
                audio: known.audio,
              }
            : current,
        );
        again(RETRY_MS);
      } finally {
        running = false;
      }
    };
    const online = () => again(0);
    window.addEventListener("online", online);
    void pass();
    return () => {
      abort.abort();
      window.clearTimeout(timer);
      window.removeEventListener("online", online);
    };
  }, [token, seat, settled, sink, removedByHost, run]);

  const retry = useCallback(() => {
    setPhase({ kind: "sending", percent: 0 });
    setRun((value) => value + 1);
  }, []);

  return { phase, found, retry };
}
