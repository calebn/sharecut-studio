import { act, fireEvent, render } from "@testing-library/react";
import { StrictMode, useState } from "react";
import { createPortal } from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubPictureWindow } from "../test/pictureWindow";
import type { SlotVideo } from "../video/slotBuffers";
import { BufferedVideo } from "./BufferedVideo";

const CLOCK = { segmentStartSec: 0, segmentEndSec: 60 };
const piece = (name: string): SlotVideo => ({
  url: `/${name}.mp4`,
  quickFp: name,
});
const onFail = vi.fn();
const loaded: HTMLMediaElement[] = [];

type ShotProps = { readonly at: number; readonly sameSlot?: boolean };

/** One shot of the show, with the next one waiting once it plays. */
function Shot({ at, sameSlot = false }: ShotProps) {
  return (
    <BufferedVideo
      key={sameSlot ? "slot" : at}
      video={piece(`shot-${at}`)}
      upcoming={{ surface: piece(`shot-${at + 1}`), startSec: 0 }}
      clock={CLOCK}
      reloadEpoch={0}
      onArrive={() => undefined}
      onFail={onFail}
    />
  );
}

const inPage = (page: Document = document) => [
  ...page.querySelectorAll("video"),
];
const files = (videos: readonly HTMLVideoElement[]) =>
  videos.map((video) => video.getAttribute("src"));

/** The shot on screen gets its picture, so the next one loads. */
const arrives = async (page: Document = document) => {
  const [video] = inPage(page).filter((one) => !one.dataset.pending);
  await act(async () => {
    fireEvent.loadedData(video as HTMLVideoElement);
  });
};

function watchLoads(media: typeof HTMLMediaElement) {
  vi.spyOn(media.prototype, "load").mockImplementation(function load(
    this: HTMLMediaElement,
  ) {
    // The browser takes up whatever file it has now.
    if (!this.hasAttribute("src")) loaded.push(this);
  });
}

describe("BufferedVideo", () => {
  beforeEach(() => {
    loaded.length = 0;
    onFail.mockClear();
    watchLoads(HTMLMediaElement);
  });
  afterEach(() => vi.restoreAllMocks());

  it.each([
    { cut: "to another camera", sameSlot: false },
    { cut: "in the same camera", sameSlot: true },
  ])("lets go of each file after a cut $cut", async ({ sameSlot }) => {
    const seen = new Set<HTMLVideoElement>();
    const { rerender, unmount } = render(<Shot at={0} sameSlot={sameSlot} />);
    for (let at = 0; at <= 20; at += 1) {
      await act(async () => rerender(<Shot at={at} sameSlot={sameSlot} />));
      await arrives();
      const now = inPage();
      expect(new Set(files(now))).toEqual(
        new Set([`/shot-${at}.mp4`, `/shot-${at + 1}.mp4`]),
      );
      for (const video of now) seen.add(video);
      // Two for the shot on screen, however many cuts there were.
      const holding = [...seen].filter((video) => video.hasAttribute("src"));
      expect(new Set(holding)).toEqual(new Set(now));
    }

    await act(async () => unmount());
    expect(new Set(loaded)).toEqual(seen);
  });

  it("stops one that was playing", async () => {
    const { unmount } = render(<Shot at={0} />);
    const [video] = inPage() as [HTMLVideoElement];
    vi.spyOn(video, "paused", "get").mockReturnValue(false);
    const pause = vi.spyOn(video, "pause").mockReturnValue();
    unmount();
    pause.mockClear();
    await act(async () => undefined);
    expect(pause).toHaveBeenCalledOnce();
    expect(video).not.toHaveAttribute("src");
  });

  it("keeps the files where React mounts it twice", async () => {
    const { rerender } = render(<Shot at={0} />, { wrapper: StrictMode });
    await arrives();
    expect(files(inPage())).toEqual(["/shot-0.mp4", "/shot-1.mp4"]);
    await act(async () => rerender(<Shot at={1} />));
    await arrives();
    expect(files(inPage())).toEqual(["/shot-1.mp4", "/shot-2.mp4"]);
    expect(inPage().some((video) => loaded.includes(video))).toBe(false);
  });

  it("reports no failure for a file that it let go of", async () => {
    const { rerender } = render(<Shot at={0} />);
    const [video] = inPage() as [HTMLVideoElement];
    await act(async () => rerender(<Shot at={1} />));
    fireEvent(video, new Event("abort"));
    fireEvent(video, new Event("emptied"));
    fireEvent.error(video);
    expect(onFail).not.toHaveBeenCalled();

    fireEvent.error(inPage()[0] as HTMLVideoElement);
    expect(onFail).toHaveBeenCalledExactlyOnceWith("/shot-1.mp4", false);
  });

  it("lets go of the files of a picture window that closes", async () => {
    const { view, remove } = stubPictureWindow();
    watchLoads(
      (view as unknown as { HTMLMediaElement: typeof HTMLMediaElement })
        .HTMLMediaElement,
    );
    let close = () => undefined as void;
    function Host() {
      const [open, setOpen] = useState(true);
      close = () => setOpen(false);
      return open ? createPortal(<Shot at={0} />, view.document.body) : null;
    }
    render(<Host />);
    await arrives(view.document);
    const videos = inPage(view.document);
    expect(files(videos)).toEqual(["/shot-0.mp4", "/shot-1.mp4"]);

    await act(async () => close());
    expect(files(videos)).toEqual([null, null]);
    expect(loaded).toEqual(expect.arrayContaining(videos));
    remove();
  });
});
