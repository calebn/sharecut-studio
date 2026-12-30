import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deferred } from "../test/deferred";
import { stallGuard } from "./stallGuard";

describe("stallGuard while it asks whether the host answers", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  async function probing() {
    const request = deferred<ArrayBuffer>();
    const probe = deferred<boolean>();
    const controller = new AbortController();
    let progress = () => {};
    const result = stallGuard(
      (io) => {
        progress = io.progress;
        return request.promise;
      },
      controller,
      1000,
      () => probe.promise,
    );
    await vi.advanceTimersByTimeAsync(1000);
    const answer = async () => {
      probe.resolve(true);
      await vi.advanceTimersByTimeAsync(0);
    };
    return { request, result, controller, answer, progress: () => progress() };
  }

  it("keeps a request that receives bytes meanwhile", async () => {
    const { request, result, controller, answer, progress } = await probing();
    progress();
    await answer();
    expect(controller.signal.aborted).toBe(false);
    const bytes = new ArrayBuffer(1);
    request.resolve(bytes);
    await expect(result).resolves.toBe(bytes);
  });

  it("does not abort a request that succeeds meanwhile", async () => {
    const { request, result, controller, answer } = await probing();
    const bytes = new ArrayBuffer(1);
    request.resolve(bytes);
    await expect(result).resolves.toBe(bytes);
    await answer();
    expect(controller.signal.aborted).toBe(false);
  });

  it("fails with the abort reason when aborted meanwhile", async () => {
    const { result, controller, answer } = await probing();
    const reason = new Error("seek");
    const failed = expect(result).rejects.toBe(reason);
    controller.abort(reason);
    await answer();
    await failed;
  });
});
