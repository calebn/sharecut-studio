import type { LeaseLocks } from "../../record/inbox/ports";

/** Exclusive, queued named locks, shared by the clients given the same instance. */
export class FakeLocks implements LeaseLocks {
  private readonly tails = new Map<string, Promise<unknown>>();
  private readonly running = new Set<string>();

  held(): Promise<string[]> {
    return Promise.resolve([...this.running]);
  }

  request(
    name: string,
    options: { signal: AbortSignal },
    run: () => Promise<void>,
  ): Promise<void> {
    const before = this.tails.get(name) ?? Promise.resolve();
    const held = before.then(async () => {
      if (options.signal.aborted) return;
      this.running.add(name);
      try {
        await run();
      } finally {
        this.running.delete(name);
      }
    });
    this.tails.set(
      name,
      held.catch(() => undefined),
    );
    return held;
  }
}
