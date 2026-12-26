/**
 * Whose camera video comes to this page over the direct path (#6041), for the
 * lines in the Record screen and the question before End room. A short gap
 * between two parts still reads as arriving; a part that broke off and wasn't
 * sent again reads as stopped.
 */
export const QUIET_MS = 15_000;

export type VideoArrival = {
  readonly participantId: string;
  /** What this page has stored of theirs since it opened. */
  readonly bytes: number;
  readonly state: "arriving" | "stopped" | "quiet";
  /** It stopped because this computer has no room for it. */
  readonly diskFull: boolean;
  /** Theirs had come in before in this room, so that it does is no news. */
  readonly again: boolean;
};

type Entry = {
  arrival: VideoArrival;
  /** It has read as arriving, now or before. */
  arrived: boolean;
  timer: ReturnType<typeof setTimeout> | undefined;
};

export class VideoArrivals {
  private readonly entries = new Map<string, Entry>();
  private readonly onChange: (arrivals: readonly VideoArrival[]) => void;

  constructor(onChange: (arrivals: readonly VideoArrival[]) => void) {
    this.onChange = onChange;
  }

  began(id: string): void {
    // A guest keeps trying a full computer; the line stays until a part fits.
    if (!this.now(id).diskFull) this.arrives(id, 0);
  }

  stored(id: string, bytes: number): void {
    this.arrives(id, bytes);
    this.settle(id, "quiet");
  }

  broke(id: string, diskFull: boolean): void {
    if (diskFull) this.set(id, { state: "stopped", diskFull });
    else if (this.now(id).state === "arriving") this.settle(id, "stopped");
  }

  /** Their page lets something else go first: no stop. */
  paused(id: string): void {
    if (this.now(id).state === "arriving") this.settle(id, "quiet");
  }

  /** Nothing more of what was coming is wanted, or left. */
  ended(id: string): void {
    if (this.now(id).state !== "quiet") {
      this.set(id, { state: "quiet", diskFull: false });
    }
  }

  /** Forgets everyone who isn't in `ids`. */
  keep(ids: ReadonlySet<string>): void {
    for (const id of [...this.entries.keys()]) {
      if (!ids.has(id)) this.forget(id);
    }
  }

  forget(id: string): void {
    clearTimeout(this.entries.get(id)?.timer);
    if (this.entries.delete(id)) this.report();
  }

  private now(id: string): VideoArrival {
    return (
      this.entries.get(id)?.arrival ?? {
        participantId: id,
        bytes: 0,
        state: "quiet",
        diskFull: false,
        again: false,
      }
    );
  }

  private arrives(id: string, bytes: number): void {
    const before = this.now(id);
    const goesOn = before.state === "arriving";
    this.set(id, {
      bytes: before.bytes + bytes,
      state: "arriving",
      diskFull: false,
      again: goesOn ? before.again : this.entries.get(id)?.arrived === true,
    });
  }

  /** Reads as `state` unless something else happens first. */
  private settle(id: string, state: VideoArrival["state"]): void {
    const entry = this.entries.get(id);
    if (!entry) return;
    clearTimeout(entry.timer);
    entry.timer = setTimeout(() => this.set(id, { state }), QUIET_MS);
  }

  private set(id: string, next: Partial<VideoArrival>): void {
    clearTimeout(this.entries.get(id)?.timer);
    this.change(id, next);
  }

  private change(id: string, next: Partial<VideoArrival>): void {
    const before = this.entries.get(id);
    const arrival = { ...this.now(id), ...next };
    this.entries.set(id, {
      arrival,
      arrived: before?.arrived === true || arrival.state === "arriving",
      timer: before?.timer,
    });
    this.report();
  }

  private report(): void {
    this.onChange([...this.entries.values()].map((entry) => entry.arrival));
  }
}
