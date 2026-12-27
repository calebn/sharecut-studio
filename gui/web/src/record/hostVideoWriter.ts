import { ApiError } from "../utils/apiError";
import type { HostVideoEnd, HostVideoHttp } from "./hostVideoHttp";
import type {
  OpenedSegment,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";

/** What the server takes in one request (`_DEFAULT_GUI_MAX_BODY`). */
const PIECE_BYTES = 4 * 1024 * 1024;
/** What may wait in this page's memory while the server is away: about 50 s at 1080p. */
export const HELD_MAX_BYTES = 64 * 1024 * 1024;
const RETRY_FIRST_MS = 500;
const RETRY_MAX_MS = 5000;
/** Refusals that need no word: the host discarded the take or declined. */
const QUIET = ["take_discarded", "record_consent_required"];
/** The project's disk is not connected. */
const AWAY = "project_not_found";
/** The server closed the segment itself, some time after the take. */
const CLOSED = "video_upload_gone";

export type HostVideoStop = "disk_full" | "behind" | "failed";

export type HostVideoState = {
  /** The camera records, or some of its video is on its way to the project. */
  readonly saving: boolean;
  /** Why recording stopped, until some is saved again. */
  readonly stopped: {
    readonly why: HostVideoStop;
    readonly takeIndex: number;
  } | null;
  /** Nothing is recorded until `allow`. */
  readonly held: boolean;
  /** The server has been away or busy for several seconds. */
  readonly stuck: boolean;
};

export const NO_HOST_VIDEO: HostVideoState = {
  saving: false,
  stopped: null,
  held: false,
  stuck: false,
};

export type HostVideoWriter = VideoWriterSink & {
  /** Tells the state now and at each change. */
  readonly subscribe: (listen: (state: HostVideoState) => void) => () => void;
  /** Lets the next stretch of recording try again after a stop. */
  readonly allow: () => void;
};

type Segment = OpenedSegment & {
  readonly takeIndex: number;
  /** The server's number, once it has opened the segment. */
  index: number | null;
  sentBytes: number;
  readonly pieces: Uint8Array[];
  end: HostVideoEnd | null;
  finished: boolean;
};

/** A refusal that asking again won't change; null for a server or a disk that is away or busy. */
function refusalOf(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const { status, code } = error;
  if (code === AWAY) return null;
  const final = status === 507 || (status !== null && status < 500);
  return final ? (code ?? "") : null;
}

/**
 * Writes the host's camera into the project as it is recorded (#6042). Requests
 * go one at a time and in order. While the server is away the fragments wait in
 * memory; once that is full the video stops, and the audio goes on.
 */
export function createHostVideoWriter(http: HostVideoHttp): HostVideoWriter {
  const listeners = new Set<(state: HostVideoState) => void>();
  let state = NO_HOST_VIDEO;
  let segments: Segment[] = [];
  let running = false;
  /** The recorder has a segment open, though perhaps no video of it yet. */
  let recording = false;
  /** Segments that were already open at the last stop don't take its reason back. */
  let before: readonly Segment[] = [];

  const change = (next: Partial<HostVideoState>) => {
    state = { ...state, ...next };
    for (const listen of listeners) listen(state);
  };

  const stop = (why: HostVideoStop, takeIndex: number) => {
    segments = [];
    recording = false;
    change({
      saving: false,
      stopped: { why, takeIndex },
      held: true,
      stuck: false,
    });
  };

  const heldBytes = () =>
    segments
      .flatMap(({ pieces }) => pieces)
      .reduce((sum, { byteLength }) => sum + byteLength, 0);

  /** The segment's next request; null when it has none for now. */
  const next = (segment: Segment): (() => Promise<void>) | null => {
    const { takeIndex, index, pieces, end } = segment;
    if (end?.byte_length === 0 && index === null) return null;
    if (index === null) {
      return async () => {
        segment.index = await http.open({
          take_index: takeIndex,
          start_session_sec: segment.startSec,
          rung_id: segment.rung,
        });
      };
    }
    const piece = pieces[0];
    if (piece) {
      return async () => {
        await http.append(takeIndex, index, segment.sentBytes, piece);
        pieces.shift();
        segment.sentBytes += piece.byteLength;
        const asked = segments.includes(segment) && !before.includes(segment);
        if (state.stopped !== null && asked) {
          before = [];
          change({ stopped: null });
        }
      };
    }
    if (!end || segment.finished) return null;
    return async () => {
      await http.finish(takeIndex, index, end);
      segment.finished = true;
    };
  };

  const run = async () => {
    if (running) return;
    running = true;
    let wait = RETRY_FIRST_MS;
    for (let segment = segments[0]; segment; segment = segments[0]) {
      const request = next(segment);
      if (!request) {
        if (!segment.end) break;
        segments.shift();
        continue;
      }
      try {
        await request();
        wait = RETRY_FIRST_MS;
        if (state.stuck) change({ stuck: false });
      } catch (error) {
        const refusal = refusalOf(error);
        if (segments[0] !== segment) continue;
        if (refusal === null) {
          if (wait === RETRY_MAX_MS && !state.stuck) change({ stuck: true });
          await new Promise((resolve) => setTimeout(resolve, wait));
          wait = Math.min(wait * 2, RETRY_MAX_MS);
        } else if (QUIET.includes(refusal)) {
          segments.shift();
        } else if (refusal === CLOSED) {
          segments.shift();
          // Only this segment lost its end; the others go on.
          if (segment.pieces.length > 0) {
            const { takeIndex } = segment;
            before = [...segments];
            change({ stopped: { why: "behind", takeIndex } });
          }
        } else {
          stop(
            refusal === "disk_full" ? "disk_full" : "failed",
            (segments.at(-1) ?? segment).takeIndex,
          );
        }
      }
    }
    running = false;
    if (segments.length === 0 && !recording && state.saving) {
      change({ saving: false, stuck: false });
    }
  };

  return {
    subscribe: (listen) => {
      listeners.add(listen);
      listen(state);
      return () => listeners.delete(listen);
    },
    open: async () => {
      recording = true;
      change({ saving: true });
    },
    opened: (takeIndex, segment) => {
      segments.push({
        ...segment,
        takeIndex,
        index: null,
        sentBytes: 0,
        pieces: [],
        end: null,
        finished: false,
      });
      void run();
    },
    append: (_segmentIndex, data) => {
      const segment = segments.at(-1);
      if (!segment || segment.end) return;
      if (heldBytes() + data.byteLength > HELD_MAX_BYTES) {
        stop("behind", segment.takeIndex);
        return;
      }
      for (let at = 0; at < data.byteLength; at += PIECE_BYTES) {
        segment.pieces.push(data.subarray(at, at + PIECE_BYTES));
      }
      void run();
    },
    // The capture never waits for the server: `HELD_MAX_BYTES` bounds what it is ahead.
    flush: async () => undefined,
    finish: (_segmentIndex, bytes) => {
      recording = false;
      const segment = segments.at(-1);
      if (segment && !segment.end) segment.end = { byte_length: bytes };
      void run();
    },
    read: () => Promise.reject(new Error("This page keeps no video to read")),
    allow: () => {
      if (state.held) change({ held: false });
    },
  };
}
