const CAPACITY = 100;
const TONE_WINDOW_MS = 2000;

export type MicLogEvent =
  | "tap-subscribe"
  | "tap-unsubscribe"
  | "ctx-open"
  | "ctx-statechange"
  | "ctx-close"
  | "track-ended"
  | "track-mute"
  | "track-unmute"
  | "reacquire-start"
  | "reacquire-ok"
  | "reacquire-failed"
  | "reacquire-exhausted";

export type MicLogEntry = {
  atMs: number;
  event: MicLogEvent;
  track: MediaStreamTrack["readyState"] | null;
  muted: boolean | null;
  ctx?: AudioContextState;
  subscribers?: number;
  who?: "keeper" | "room-tone";
  error?: string;
  msSinceToneStop?: number;
};

export type MicLogInput = {
  event: MicLogEvent;
  track?: Pick<MediaStreamTrack, "readyState" | "muted"> | null;
  ctx?: AudioContextState;
  subscribers?: number;
  who?: "keeper" | "room-tone";
  error?: string;
};

declare global {
  interface Window {
    __SHARECUT_MIC_LOG?: readonly MicLogEntry[];
  }
}

const entries: MicLogEntry[] = [];
let toneStoppedAtMs: number | null = null;

if (typeof window !== "undefined") {
  Object.defineProperty(window, "__SHARECUT_MIC_LOG", {
    configurable: true,
    get: () => entries.slice(),
  });
}

export function markRoomToneStopped(): void {
  toneStoppedAtMs = performance.now();
}

export function logMicEvent(input: MicLogInput): void {
  const atMs = Math.round(performance.now());
  const entry: MicLogEntry = {
    atMs,
    event: input.event,
    track: input.track?.readyState ?? null,
    muted: input.track?.muted ?? null,
  };
  if (input.ctx !== undefined) entry.ctx = input.ctx;
  if (input.subscribers !== undefined) entry.subscribers = input.subscribers;
  if (input.who !== undefined) entry.who = input.who;
  if (input.error !== undefined) entry.error = input.error;
  if (input.event === "track-ended" && toneStoppedAtMs !== null) {
    const since = atMs - Math.round(toneStoppedAtMs);
    if (since < TONE_WINDOW_MS) entry.msSinceToneStop = since;
  }
  entries.push(entry);
  if (entries.length > CAPACITY) entries.shift();
}

export function micLogEntries(): readonly MicLogEntry[] {
  return entries.slice();
}

export function resetMicLogForTest(): void {
  entries.length = 0;
  toneStoppedAtMs = null;
}
