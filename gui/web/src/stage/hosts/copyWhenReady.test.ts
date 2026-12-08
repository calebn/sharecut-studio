import { afterEach, describe, expect, it, vi } from "vitest";
import { first, recordAt } from "../../test/at";
import { copyWhenReady } from "./copyWhenReady";

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("copyWhenReady", () => {
  it("writes the text once it arrives when the browser has no ClipboardItem", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    let arrive!: (value: string) => void;
    const copying = copyWhenReady(
      new Promise<string>((resolve) => {
        arrive = resolve;
      }),
    );
    expect(writeText).not.toHaveBeenCalled();
    arrive("https://x.test/r/a");
    await copying;
    expect(writeText).toHaveBeenCalledWith("https://x.test/r/a");
  });

  it("rejects, not throws, when the browser refuses the write at once", async () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }
    vi.stubGlobal("ClipboardItem", FakeItem);
    const write = vi.fn(() => {
      throw new Error("NotAllowedError");
    });
    const writeText = vi.fn();
    setClipboard({ write, writeText });
    let copying!: Promise<void>;
    expect(() => {
      copying = copyWhenReady(Promise.resolve("https://x.test/r/a"));
    }).not.toThrow();
    await expect(copying).rejects.toThrow("NotAllowedError");
  });

  it("starts the write inside the click, before the text exists, with ClipboardItem", async () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }
    vi.stubGlobal("ClipboardItem", FakeItem);
    const write = vi.fn().mockResolvedValue(undefined);
    const writeText = vi.fn();
    setClipboard({ write, writeText });
    let arrive!: (value: string) => void;
    const copying = copyWhenReady(
      new Promise<string>((resolve) => {
        arrive = resolve;
      }),
    );
    expect(write).toHaveBeenCalledOnce();
    const item = first(first(first(write.mock.calls))) as FakeItem;
    arrive("https://x.test/r/a");
    await copying;
    expect(await (await recordAt(item.items, "text/plain")).text()).toBe(
      "https://x.test/r/a",
    );
    expect(writeText).not.toHaveBeenCalled();
  });

  it("rejects when the text never comes", async () => {
    const writeText = vi.fn();
    setClipboard({ writeText });
    await expect(
      copyWhenReady(Promise.reject(new Error("mint failed"))),
    ).rejects.toThrow("mint failed");
    expect(writeText).not.toHaveBeenCalled();
  });

  it("rejects when the browser refuses the write", async () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }
    vi.stubGlobal("ClipboardItem", FakeItem);
    setClipboard({
      write: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    });
    await expect(copyWhenReady(Promise.resolve("x"))).rejects.toThrow(
      "NotAllowedError",
    );
  });

  describe("unhandled rejections", () => {
    class FakeItem {
      readonly items: Record<string, Promise<Blob>>;
      constructor(items: Record<string, Promise<Blob>>) {
        this.items = items;
      }
    }

    async function unhandledAfter(run: () => Promise<unknown>) {
      const seen: unknown[] = [];
      const listener = (reason: unknown) => seen.push(reason);
      process.on("unhandledRejection", listener);
      try {
        await run();
        await new Promise((resolve) => setTimeout(resolve, 0));
        await new Promise((resolve) => setTimeout(resolve, 0));
      } finally {
        process.off("unhandledRejection", listener);
      }
      return seen;
    }

    it("leaves none when the write is refused at once and the text rejects later", async () => {
      vi.stubGlobal("ClipboardItem", FakeItem);
      const refused = new Error("NotAllowedError");
      setClipboard({ write: vi.fn(() => Promise.reject(refused)) });
      let abandon!: (err: Error) => void;
      const text = new Promise<string>((_, reject) => {
        abandon = reject;
      });
      let outcome: unknown;
      const seen = await unhandledAfter(async () => {
        const copying = copyWhenReady(text).catch((err: unknown) => {
          outcome = err;
        });
        await copying;
        abandon(new Error("abandoned"));
      });
      expect(outcome).toBe(refused);
      expect(seen).toEqual([]);
    });

    it("keeps the blob handled when write throws and the text rejects later (guard)", async () => {
      vi.stubGlobal("ClipboardItem", FakeItem);
      setClipboard({
        write: vi.fn(() => {
          throw new Error("NotAllowedError");
        }),
      });
      let abandon!: (err: Error) => void;
      const text = new Promise<string>((_, reject) => {
        abandon = reject;
      });
      const seen = await unhandledAfter(async () => {
        await copyWhenReady(text).catch(() => undefined);
        abandon(new Error("abandoned"));
      });
      expect(seen).toEqual([]);
    });

    it("keeps the cause and no unhandled rejection when write awaits the blob (guard)", async () => {
      vi.stubGlobal("ClipboardItem", FakeItem);
      setClipboard({
        write: vi.fn(async ([item]: FakeItem[]) => {
          await item?.items["text/plain"];
        }),
      });
      const cause = new Error("abandoned");
      let abandon!: (err: Error) => void;
      const text = new Promise<string>((_, reject) => {
        abandon = reject;
      });
      let outcome: unknown;
      const seen = await unhandledAfter(async () => {
        const copying = copyWhenReady(text).catch((err: unknown) => {
          outcome = err;
        });
        abandon(cause);
        await copying;
      });
      expect(outcome).toBe(cause);
      expect(seen).toEqual([]);
    });

    it("keeps the rejection reaching the caller once without ClipboardItem (guard)", async () => {
      setClipboard({ writeText: vi.fn() });
      const cause = new Error("mint failed");
      const outcomes: unknown[] = [];
      const seen = await unhandledAfter(async () => {
        await copyWhenReady(Promise.reject(cause)).catch((err: unknown) => {
          outcomes.push(err);
        });
      });
      expect(outcomes).toEqual([cause]);
      expect(seen).toEqual([]);
    });
  });

  it("reports an unavailable clipboard", async () => {
    setClipboard(undefined);
    await expect(copyWhenReady(Promise.resolve("x"))).rejects.toThrow(
      "Clipboard unavailable",
    );
  });
});
