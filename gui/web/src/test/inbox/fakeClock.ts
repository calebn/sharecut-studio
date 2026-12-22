import type { Clock } from "../../record/inbox/schedule";

/** Time moves only when a test moves it. */
export class FakeClock implements Clock {
  private time = 1_000 * 86_400_000;
  private nextId = 0;
  private readonly timers = new Map<number, { at: number; run: () => void }>();

  now = (): number => this.time;

  setTimeout = (run: () => void, ms: number): number => {
    this.nextId += 1;
    this.timers.set(this.nextId, { at: this.time + ms, run });
    return this.nextId;
  };

  clearTimeout = (handle: unknown): void => {
    this.timers.delete(handle as number);
  };

  /** Delays of the timers now armed, soonest first. */
  pending(): number[] {
    return [...this.timers.values()]
      .map((timer) => timer.at - this.time)
      .sort((a, b) => a - b);
  }

  /** When the soonest armed timer is due, or null. */
  nextAt(): number | null {
    const all = [...this.timers.values()].map((timer) => timer.at);
    return all.length ? Math.min(...all) : null;
  }

  /** Time passed inside a call; armed timers keep the time they had left. */
  jump(ms: number): void {
    this.time += ms;
    for (const timer of this.timers.values()) timer.at += ms;
  }

  /** The wall clock was set; armed timers keep the time they had left. */
  jumpWall = (ms: number): void => this.jump(ms);

  advance(ms: number): void {
    const end = this.time + ms;
    for (;;) {
      const due = [...this.timers.entries()]
        .filter(([, timer]) => timer.at <= end)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      this.timers.delete(due[0]);
      this.time = Math.max(this.time, due[1].at);
      due[1].run();
    }
    this.time = end;
  }
}
