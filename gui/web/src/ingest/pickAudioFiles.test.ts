import { afterEach, describe, expect, it, vi } from "vitest";
import { pickAudioFiles } from "./ingestFiles";

describe("pickAudioFiles", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function startPicker(): {
    promise: Promise<File[]>;
    input: HTMLInputElement;
  } {
    const inputs: HTMLInputElement[] = [];
    const create = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation(((
      tagName: string,
    ) => {
      const el = create(tagName);
      if (tagName.toLowerCase() === "input") {
        const input = el as HTMLInputElement;
        vi.spyOn(input, "click").mockImplementation(() => {});
        inputs.push(input);
      }
      return el;
    }) as typeof document.createElement);
    const promise = pickAudioFiles(false);
    const input = inputs[0];
    if (!input) {
      throw new Error("expected file input");
    }
    return { promise, input };
  }

  it("keeps files that arrive long after the window has focus again", async () => {
    vi.useFakeTimers();
    const { promise, input } = startPicker();
    window.dispatchEvent(new Event("focus"));
    await vi.advanceTimersByTimeAsync(5_000);
    const file = new File(["wav"], "take.wav", { type: "audio/wav" });
    Object.defineProperty(input, "files", { value: [file] });
    input.dispatchEvent(new Event("change"));
    await expect(promise).resolves.toEqual([file]);
  });

  it("resolves empty when the picker was cancelled", async () => {
    const { promise, input } = startPicker();
    expect(input.accept).toContain(".opus");
    input.dispatchEvent(new Event("cancel"));
    await expect(promise).resolves.toEqual([]);
    expect(input.isConnected).toBe(false);
  });
});
