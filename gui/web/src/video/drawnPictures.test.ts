import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { ApiError } from "../utils/apiError";
import {
  createBusyHost,
  createDrawnPictures,
  MAX_DRAWN_PICTURES,
} from "./drawnPictures";

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

type Moment = { readonly id: string; readonly at: number };
const item = (id: string, at = 0): Moment => ({ id, at });

describe("createDrawnPictures", () => {
  const revoke = vi.fn();
  const draw = vi.fn(
    async ({ id }: Moment, _signal: AbortSignal) => new Blob([id]),
  );
  const create = (
    options: Pick<
      Parameters<typeof createDrawnPictures<Moment>>[0],
      "host" | "onlyIts"
    > = {},
  ) =>
    createDrawnPictures<Moment>({
      ...options,
      draw,
      keyOf: ({ id, at }) => `${id}@${at}`,
      groupOf: ({ id }) => id,
    });
  const drawn = () => draw.mock.calls.map(([{ id }]) => id);

  beforeEach(() => {
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++count}`);
    URL.revokeObjectURL = revoke;
  });
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("draws each picture once, one at a time, and says when it is there", async () => {
    const pictures = create();
    const changed = vi.fn();
    pictures.subscribe(changed);
    pictures.want([item("one"), item("two")]);
    expect(drawn()).toEqual(["one"]);
    await settle();
    pictures.want([item("one"), item("two")]);
    await settle();
    expect(drawn()).toEqual(["one", "two"]);
    expect(changed).toHaveBeenCalledTimes(2);
    expect(pictures.urlOf(item("one"))).toBe("blob:1");
    expect(pictures.urlOf(item("two"))).toBe("blob:2");
  });

  it("skips the ones a drag only passed", async () => {
    const pictures = create();
    for (let i = 0; i < 40; i += 1) {
      pictures.want([item(`${i}`), item(`${i + 1}`)]);
    }
    await settle();
    expect(drawn()).toEqual(["0", "39", "40"]);
  });

  it("tries a failed one once more, and again when it is wanted later", async () => {
    draw.mockRejectedValue(new Error("no ffmpeg"));
    const pictures = create();
    pictures.want([item("one")]);
    await settle();
    expect(drawn()).toEqual(["one", "one"]);
    expect(pictures.failed(item("one"))).toBe(true);
    pictures.want([item("one"), item("two")]);
    await settle();
    expect(drawn()).toEqual(["one", "one", "two", "two"]);
    pictures.want([]);
    draw.mockResolvedValue(new Blob());
    pictures.want([item("one")]);
    await settle();
    expect(pictures.urlOf(item("one"))).not.toBeNull();
  });

  const busy = new ApiError("busy", "rate_limited", 429, null, null, 2);
  const fakeClock = () => {
    vi.useFakeTimers();
    onTestFinished(() => void vi.useRealTimers());
  };

  it("waits as long as a busy host says, for as long as a picture is wanted", async () => {
    fakeClock();
    const pictures = create();
    for (let i = 0; i < 5; i += 1) draw.mockRejectedValueOnce(busy);
    pictures.want([item("title")]);
    for (let asked = 1; asked <= 5; asked += 1) {
      await vi.advanceTimersByTimeAsync(1999);
      expect(drawn()).toHaveLength(asked);
      expect(pictures.failed(item("title"))).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
    }
    expect(pictures.urlOf(item("title"))).not.toBeNull();
  });

  it("asks a busy host for nothing during a drag, and then only for where it ended", async () => {
    fakeClock();
    const host = createBusyHost();
    const clips = create({ host });
    const captions = create({ host });
    draw.mockRejectedValueOnce(busy);
    clips.want([item("clip", 0), item("title")]);
    for (let at = 1; at <= 19; at += 1) {
      await vi.advanceTimersByTimeAsync(100);
      clips.want([item("clip", at), item("title")]);
      captions.want([item("caption", at)]);
    }
    expect(draw).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(100);
    expect(draw.mock.calls.slice(1).map(([asked]) => asked)).toEqual([
      item("clip", 19),
      item("title"),
      item("caption", 19),
    ]);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(draw).toHaveBeenCalledTimes(4);
  });

  it("goes on with the others where a refusal is about one picture", async () => {
    fakeClock();
    const pictures = create({ onlyIts: (failure) => failure === busy });
    draw.mockRejectedValueOnce(busy);
    pictures.want([item("clip", 5), item("title")]);
    await vi.advanceTimersByTimeAsync(1999);
    expect(drawn()).toEqual(["clip", "title"]);
    await vi.advanceTimersByTimeAsync(1);
    expect(drawn()).toEqual(["clip", "title", "clip"]);
  });

  it("lets go of the ones unused for longest, never of one on screen", async () => {
    const pictures = create();
    pictures.want([item("old"), item("shown")]);
    await settle();
    const later = Array.from({ length: MAX_DRAWN_PICTURES }, (_, i) =>
      item(`${i}`),
    );
    pictures.want([item("shown"), ...later]);
    await settle();
    expect(pictures.urlOf(item("old"))).toBeNull();
    expect(revoke).toHaveBeenCalledTimes(1);
    for (const kept of [item("shown"), ...later]) {
      expect(pictures.urlOf(kept)).not.toBeNull();
    }
  });

  it("shows the last moment of a clip until the next one is there", async () => {
    const pictures = create();
    pictures.want([item("clip", 1)]);
    await settle();
    pictures.want([item("clip", 2)]);
    expect(pictures.urlOf(item("clip", 2))).toBe("blob:1");
    await settle();
    expect(pictures.urlOf(item("clip", 2))).toBe("blob:2");
    expect(pictures.urlOf(item("other"))).toBeNull();
  });

  it("drops a picture that arrives after it was let go", async () => {
    const pictures = create();
    pictures.want([item("one")]);
    pictures.clear();
    await settle();
    expect(pictures.urlOf(item("one"))).toBeNull();
    expect(draw.mock.calls[0]?.[1].aborted).toBe(true);
    pictures.want([item("one")]);
    await settle();
    expect(pictures.urlOf(item("one"))).not.toBeNull();
  });
});
