import { describe, expect, it, vi } from "vitest";
import { loadWorkletModule } from "./workletModule";

function ctxOf(addModule: (url: string) => Promise<void>) {
  return { audioWorklet: { addModule } } as unknown as BaseAudioContext;
}

async function fails(ctx: BaseAudioContext, url: string): Promise<void> {
  await loadWorkletModule(ctx, url).then(
    () => {
      throw new Error("expected a failure");
    },
    () => undefined,
  );
}

describe("loadWorkletModule", () => {
  it("loads the first attempt from the plain url", async () => {
    const addModule = vi.fn(async (_url: string) => undefined);
    await loadWorkletModule(ctxOf(addModule), "/w/processor.js");
    expect(addModule).toHaveBeenCalledTimes(1);
    expect(addModule).toHaveBeenCalledWith("/w/processor.js");
  });

  it("shares one load per context and url", async () => {
    const addModule = vi.fn(async (_url: string) => undefined);
    const ctx = ctxOf(addModule);
    const first = loadWorkletModule(ctx, "/w/processor.js");
    const second = loadWorkletModule(ctx, "/w/processor.js");
    expect(second).toBe(first);
    await first;
    expect(addModule).toHaveBeenCalledTimes(1);
  });

  it("loads again with retry=1 after a failure, and keeps counting", async () => {
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error("a"))
      .mockRejectedValueOnce(new Error("b"))
      .mockResolvedValue(undefined);
    const ctx = ctxOf(addModule);
    await fails(ctx, "/w/processor.js");
    await fails(ctx, "/w/processor.js");
    await loadWorkletModule(ctx, "/w/processor.js");
    expect(addModule.mock.calls.map(([url]) => url)).toEqual([
      "/w/processor.js",
      "/w/processor.js?retry=1",
      "/w/processor.js?retry=2",
    ]);
  });

  it("joins the retry to an existing query with an ampersand", async () => {
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error("a"))
      .mockResolvedValue(undefined);
    const ctx = ctxOf(addModule);
    await fails(ctx, "/w/processor.js?v=3");
    await loadWorkletModule(ctx, "/w/processor.js?v=3");
    expect(addModule.mock.calls.map(([url]) => url)).toEqual([
      "/w/processor.js?v=3",
      "/w/processor.js?v=3&retry=1",
    ]);
  });

  it("counts failures per context and per url", async () => {
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error("a"))
      .mockResolvedValue(undefined);
    const broken = ctxOf(addModule);
    await fails(broken, "/w/a.js");
    await loadWorkletModule(broken, "/w/b.js");
    await loadWorkletModule(ctxOf(addModule), "/w/a.js");
    expect(addModule.mock.calls.map(([url]) => url)).toEqual([
      "/w/a.js",
      "/w/b.js",
      "/w/a.js",
    ]);
  });

  it("rejects a synchronous addModule throw without caching it", async () => {
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockImplementationOnce(() => {
        throw new Error("sync");
      })
      .mockResolvedValue(undefined);
    const ctx = ctxOf(addModule);
    await expect(loadWorkletModule(ctx, "/w/a.js")).rejects.toThrow("sync");
    await loadWorkletModule(ctx, "/w/a.js");
    expect(addModule).toHaveBeenCalledTimes(2);
  });

  it("keeps a failed load from being shared with the next caller", async () => {
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error("a"))
      .mockResolvedValue(undefined);
    const ctx = ctxOf(addModule);
    const first = loadWorkletModule(ctx, "/w/a.js");
    await first.catch(() => undefined);
    const second = loadWorkletModule(ctx, "/w/a.js");
    expect(second).not.toBe(first);
    await second;
  });
});
