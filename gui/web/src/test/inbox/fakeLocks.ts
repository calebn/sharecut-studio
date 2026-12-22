import type { LeaseLocks } from "../../record/inbox/inbox";

/** Exclusive, queued named locks, shared by the clients given the same instance. */
export class FakeLocks implements LeaseLocks {
  private readonly tails = new Map<string, Promise<unknown>>();

  request(
    name: string,
    options: { signal: AbortSignal },
    run: () => Promise<void>,
  ): Promise<void> {
    const before = this.tails.get(name) ?? Promise.resolve();
    const held = before.then(async () => {
      if (!options.signal.aborted) await run();
    });
    this.tails.set(
      name,
      held.catch(() => undefined),
    );
    return held;
  }
}
