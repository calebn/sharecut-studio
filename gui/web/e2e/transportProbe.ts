import type { Page } from "@playwright/test";

export interface ProbeSegment {
  id: number;
  startFrame: number;
  endFrame: number;
}

export interface ProbeTrack {
  id: string;
  segments: ProbeSegment[];
}

export type ProbeMessage =
  | { kind: "layout"; tracks: ProbeTrack[] }
  | {
      kind: "load";
      segmentId: number;
      startFrame: number;
      length: number;
      channels: number;
    }
  | { kind: "seek"; frame: number }
  | { kind: "rate"; rate: number }
  | { kind: "bounds"; startFrame: number; endFrame: number }
  | { kind: "gains"; gains: number[]; master: number }
  | { kind: "play" }
  | { kind: "pause" }
  | { kind: "tick"; state: string }
  | { kind: "edge"; side: string };

/** Where the transport was (`frame`) at an audio-context frame (`ctxFrame`). */
export interface ProbeTick {
  state: string;
  frame: number;
  rate: number;
  ctxFrame: number;
}

export interface TransportProbe {
  sampleRate: number;
  messages: ProbeMessage[];
  ticks: ProbeTick[];
}

export async function installTransportProbe(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const Base = window.AudioWorkletNode;
    if (typeof Base !== "function") return;
    const probe: TransportProbe = { sampleRate: 0, messages: [], ticks: [] };
    (window as Window & { transportProbe?: TransportProbe }).transportProbe =
      probe;
    const summary = (message: Record<string, unknown>): ProbeMessage | null => {
      switch (message.type) {
        case "layout": {
          const layout = message.layout as {
            tracks: {
              id: string;
              segments: ProbeSegment[];
            }[];
          };
          return {
            kind: "layout",
            tracks: layout.tracks.map((track) => ({
              id: track.id,
              segments: track.segments.map((s) => ({
                id: s.id,
                startFrame: s.startFrame,
                endFrame: s.endFrame,
              })),
            })),
          };
        }
        case "load": {
          const w = message.window as {
            segmentId: number;
            startFrame: number;
            channels: Float32Array[];
          };
          return {
            kind: "load",
            segmentId: w.segmentId,
            startFrame: w.startFrame,
            length: w.channels[0]?.length ?? 0,
            channels: w.channels.length,
          };
        }
        case "seek":
          return { kind: "seek", frame: message.frame as number };
        case "rate":
          return { kind: "rate", rate: message.rate as number };
        case "bounds":
          return {
            kind: "bounds",
            startFrame: message.startFrame as number,
            endFrame: message.endFrame as number,
          };
        case "gains":
          return {
            kind: "gains",
            gains: message.gains as number[],
            master: message.master as number,
          };
        case "play":
          return { kind: "play" };
        case "pause":
          return { kind: "pause" };
        default:
          return null;
      }
    };
    let lastState = "";
    class ProbedNode extends Base {
      constructor(
        ctx: BaseAudioContext,
        name: string,
        options?: AudioWorkletNodeOptions,
      ) {
        super(ctx, name, options);
        if (name !== "sharecut-transport") return;
        probe.sampleRate = ctx.sampleRate;
        const port = this.port;
        const post = port.postMessage.bind(port) as (
          message: unknown,
          transfer?: Transferable[],
        ) => void;
        port.postMessage = (message: unknown, transfer?: unknown) => {
          const entry = summary(message as Record<string, unknown>);
          if (entry) probe.messages.push(entry);
          post(message, transfer as Transferable[] | undefined);
        };
        port.addEventListener("message", (event: MessageEvent) => {
          const data = event.data as Partial<ProbeTick> & { type?: string };
          if (data.type === "tick" && typeof data.state === "string") {
            const { state, frame, rate, ctxFrame } = data as ProbeTick;
            probe.ticks.push({ state, frame, rate, ctxFrame });
            if (data.state === lastState) return;
            lastState = data.state;
            probe.messages.push({ kind: "tick", state: data.state });
          } else if (data.type === "edge") {
            probe.messages.push({
              kind: "edge",
              side: String((data as { side?: unknown }).side),
            });
          }
        });
      }
    }
    window.AudioWorkletNode = ProbedNode;
  });
}

export async function transportMessages(page: Page): Promise<TransportProbe> {
  const probe = await page.evaluate(
    () =>
      (window as Window & { transportProbe?: TransportProbe }).transportProbe ??
      null,
  );
  return probe ?? { sampleRate: 0, messages: [], ticks: [] };
}

export function lastLayout(messages: readonly ProbeMessage[]): ProbeTrack[] {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m?.kind === "layout") return m.tracks;
  }
  return [];
}

export function loadedSegmentIds(
  messages: readonly ProbeMessage[],
): Set<number> {
  const ids = new Set<number>();
  for (const m of messages) if (m.kind === "load") ids.add(m.segmentId);
  return ids;
}

export function reachedPlaying(messages: readonly ProbeMessage[]): boolean {
  return messages.some((m) => m.kind === "tick" && m.state === "playing");
}
