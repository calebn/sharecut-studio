import { canWriteKeeper, type KeeperGate } from "./segments";

type Gate = KeeperGate & { sessionId: string; participantId: string };
type Chunk = { pcm: Float32Array; rate: number; at: number };
type Window = {
  gate: Gate;
  from: number;
  chunks: (Chunk | null)[];
  gap: boolean;
};
type Writer = (
  pcm: Float32Array,
  rate: number,
  at: number,
  muted: boolean,
) => void;

function sameTake(a: Gate, b: Gate) {
  return (
    a.sessionId === b.sessionId &&
    a.participantId === b.participantId &&
    a.takeIndex === b.takeIndex &&
    a.role === b.role
  );
}

/** Register permission changes synchronously, even when the previous WAV is still
 * opening. Only the active window can deliver to the writer. */
export class CaptureWindow {
  private active?: Window;
  private pending: Window[] = [];
  private mutedFrom?: number;
  private queuedMs = 0;
  private readonly write: Writer;
  private readonly missing: (take: number) => void;
  constructor(write: Writer, missing: (take: number) => void) {
    this.write = write;
    this.missing = missing;
  }

  transition(gate: Gate, from: number) {
    const last = this.pending.at(-1) ?? this.active;
    if (
      last &&
      sameTake(last.gate, gate) &&
      canWriteKeeper(last.gate) === canWriteKeeper(gate) &&
      last.gate.muted === gate.muted
    )
      return;
    const next: Window = { gate, from, chunks: [], gap: false };
    this.pending.push(next);
    return () => {
      const previous = this.active;
      this.mutedFrom =
        previous &&
        canWriteKeeper(previous.gate) &&
        sameTake(previous.gate, gate) &&
        previous.gate.muted
          ? previous.from
          : undefined;
      this.pending.shift();
      this.active = next;
      for (const chunk of next.chunks) {
        if (!chunk) {
          this.missing(gate.takeIndex);
          continue;
        }
        this.queuedMs -= (chunk.pcm.length * 1000) / chunk.rate;
        this.write(chunk.pcm, chunk.rate, chunk.at, gate.muted);
      }
      next.chunks = [];
      if (next.gap) this.missing(gate.takeIndex);
    };
  }

  gap(from?: number, until?: number) {
    const start = from ?? this.active?.from ?? -Infinity;
    const end = until ?? Infinity;
    if (end <= start) return;
    for (let i = -1; i < this.pending.length; i++) {
      const win = i < 0 ? this.active : this.pending[i];
      if (
        !win ||
        !canWriteKeeper(win.gate) ||
        win.from >= end ||
        (this.pending[i + 1]?.from ?? Infinity) <= start
      )
        continue;
      if (i < 0) this.missing(win.gate.takeIndex);
      else if (win.chunks.at(-1) !== null) win.chunks.push(null);
    }
  }
  push(pcm: Float32Array, rate: number, at: number) {
    if (!Number.isFinite(at) || !Number.isFinite(rate) || rate <= 0) {
      this.gap();
      return;
    }
    let offset = 0;
    const active = this.active;
    const before = (wall: number) =>
      Math.min(
        pcm.length,
        Math.max(0, Math.ceil(((wall - at) * rate) / 1000 - 0.0001)),
      );
    if (active && at < active.from) {
      offset = before(active.from);
      if (this.mutedFrom !== undefined && canWriteKeeper(active.gate)) {
        const start = before(this.mutedFrom);
        if (start < offset)
          this.write(
            pcm.subarray(start, offset),
            rate,
            at + (start * 1000) / rate,
            true,
          );
      }
    }
    for (let i = -1; i < this.pending.length && offset < pcm.length; i++) {
      const win = i < 0 ? active : this.pending[i];
      const next = this.pending[i + 1];
      const end = next ? before(next.from) : pcm.length;
      if (win && canWriteKeeper(win.gate) && end > offset) {
        const part =
          offset === 0 && end === pcm.length ? pcm : pcm.subarray(offset, end);
        const time = at + (offset * 1000) / rate;
        if (i < 0) this.write(part, rate, time, win.gate.muted);
        else if (this.queuedMs + (part.length * 1000) / rate <= 5 * 60 * 1000) {
          this.queuedMs += (part.length * 1000) / rate;
          win.chunks.push({ pcm: part, rate, at: time });
        } else win.gap = true;
      }
      offset = Math.max(offset, end);
    }
  }
}
