import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type CaptionLook,
  createCaptionPictures,
  MAX_CAPTION_PICTURES,
} from "./captionPictures";

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

const caption = (text: string, margin_v = 0) => ({ lines: [text], margin_v });

describe("createCaptionPictures", () => {
  const revoke = vi.fn();
  const draw = vi.fn(
    async ({ lines }: CaptionLook, _signal: AbortSignal) =>
      new Blob([lines.join("\n")]),
  );
  const drawn = () => draw.mock.calls.map(([{ lines }]) => lines[0]);

  beforeEach(() => {
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++count}`);
    URL.revokeObjectURL = revoke;
  });
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("draws each caption once, one at a time, and says when it is there", async () => {
    const pictures = createCaptionPictures(draw);
    const changed = vi.fn();
    pictures.subscribe(changed);
    pictures.want([caption("one"), caption("two")]);
    expect(drawn()).toEqual(["one"]);
    await settle();
    pictures.want([caption("one"), caption("two")]);
    await settle();
    expect(drawn()).toEqual(["one", "two"]);
    expect(changed).toHaveBeenCalledTimes(2);
    expect(pictures.urlOf(caption("one"))).toBe("blob:1");
    expect(pictures.urlOf(caption("two"))).toBe("blob:2");
    expect(pictures.urlOf(caption("two", 240))).toBeNull();
  });

  it("skips the captions a drag only passed", async () => {
    const pictures = createCaptionPictures(draw);
    for (let i = 0; i < 40; i += 1) {
      pictures.want([caption(`${i}`), caption(`${i + 1}`)]);
    }
    await settle();
    expect(drawn()).toEqual(["0", "39", "40"]);
  });

  it("tries a failed one once more, and again when it is wanted later", async () => {
    draw.mockRejectedValue(new Error("no ffmpeg"));
    const pictures = createCaptionPictures(draw);
    pictures.want([caption("one")]);
    await settle();
    expect(drawn()).toEqual(["one", "one"]);
    draw.mockResolvedValue(new Blob());
    pictures.want([caption("one")]);
    await settle();
    expect(pictures.urlOf(caption("one"))).not.toBeNull();
  });

  it("lets go of the ones unused for longest, never of one on screen", async () => {
    const pictures = createCaptionPictures(draw);
    pictures.want([caption("old"), caption("shown")]);
    await settle();
    const later = Array.from({ length: MAX_CAPTION_PICTURES }, (_, i) =>
      caption(`${i}`),
    );
    pictures.want([caption("shown"), ...later]);
    await settle();
    expect(pictures.urlOf(caption("old"))).toBeNull();
    expect(revoke).toHaveBeenCalledTimes(1);
    for (const kept of [caption("shown"), ...later]) {
      expect(pictures.urlOf(kept)).not.toBeNull();
    }
  });

  it("drops a picture that arrives after it was let go", async () => {
    const pictures = createCaptionPictures(draw);
    pictures.want([caption("one")]);
    pictures.clear();
    await settle();
    expect(pictures.urlOf(caption("one"))).toBeNull();
    expect(draw.mock.calls[0]?.[1].aborted).toBe(true);
    pictures.want([caption("one")]);
    await settle();
    expect(pictures.urlOf(caption("one"))).not.toBeNull();
  });
});
