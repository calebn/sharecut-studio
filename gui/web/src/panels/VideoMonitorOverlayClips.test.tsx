import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useMemo } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  drawOverlayPicture,
  fetchVideoManifest,
  fetchVideoPrepare,
  startVideoPrepare,
  type VideoManifestResponse,
} from "../api";
import { useVideoPrepare } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { videoManifest } from "../test/videoMonitorFixtures";
import { buildMonitorOverlaysFromList } from "../video/monitorOverlays";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  drawOverlayPicture: vi.fn(),
  fetchVideoManifest: vi.fn(),
  fetchVideoPrepare: vi.fn(),
  startVideoPrepare: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const FP = "fp-city";
const CITY = {
  id: "cutaway",
  kind: "broll",
  start_sec: 10,
  end_sec: 14,
  ref: "city",
  z: 0,
  source_start: 3,
  clip: { quick_fp: FP, width: 1920, height: 1080, duration_sec: 60 },
};
const at = (playheadSec: number, isPlaying = false) =>
  act(async () => useDawStore.setState({ playheadSec, isPlaying }));
const WHOLE = {
  "16:9": { aspect: "16:9", cx: 0.5, cy: 0.5, zoom: 2, whole: true },
};
const nothing = async () => undefined;
const atStart = () => 0;

/** The monitor asks for the previews of its cameras and of b-roll in one build. */
function Picture({
  rows,
  explicitPlayheadSec,
}: {
  readonly rows: readonly unknown[];
  readonly explicitPlayheadSec?: number;
}) {
  const prepare = useVideoPrepare({
    enabled: true,
    projectPath: PATH,
    mediaKey: "fp-cam-a",
    getTargetSec: atStart,
    onProgress: nothing,
  });
  const bundle = useMemo(() => buildMonitorOverlaysFromList(rows), [rows]);
  return (
    <>
      <button type="button" onClick={prepare.retry}>
        Try again
      </button>
      <ConnectedVideoMonitorOverlayLayers
        projectPath={PATH}
        reloadEpoch={0}
        prepare={prepare}
        aspectRatio="16:9"
        bundle={bundle}
        explicitPlayheadSec={explicitPlayheadSec}
      />
    </>
  );
}
const show = (
  rows: readonly unknown[] = [CITY],
  explicitPlayheadSec?: number,
) => render(<Picture rows={rows} explicitPlayheadSec={explicitPlayheadSec} />);
const video = () => document.querySelector("video");
const clip = () => document.querySelector(".video-monitor-overlay-clip");
const row = (
  quick_fp: string,
  done: number,
  state: "ready" | "idle" | "cancelled" | "building" = done === 6
    ? "ready"
    : "idle",
) => ({
  quick_fp,
  state,
  done,
  total: 6,
  failed: 0,
  error_code: null,
});

/** What the host has made of the file: the ten seconds from each of *starts*. */
const pieces = (...starts: readonly number[]) =>
  videoManifest({
    quick_fp: FP,
    duration_sec: 60,
    tiers: {
      proxy_540p: starts.map((start_sec, index) => ({
        index,
        byte_size: 1000,
        asset_key: `proxies/540p/seg_0000${start_sec / 10}.mp4`,
        start_sec,
        end_sec: start_sec + 10,
      })),
    },
  });

describe("b-roll in the picture", () => {
  beforeEach(() => {
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++count}`);
    URL.revokeObjectURL = vi.fn();
    vi.mocked(drawOverlayPicture).mockImplementation(async () => new Blob());
    vi.mocked(startVideoPrepare).mockResolvedValue([
      row("fp-cam-a", 6),
      row(FP, 6),
    ]);
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({ quick_fp: fp }),
    );
  });
  afterEach(async () => {
    vi.clearAllMocks();
    await at(0);
  });

  it("plays the clip where the overlay is, over the host's picture of it", async () => {
    await at(11, true);
    show();
    await waitFor(() =>
      expect(video()?.src).toContain(`/api/video/assets/${FP}/`),
    );
    expect(video()?.muted).toBe(true);
    expect(screen.getByRole("img", { name: "city" })).toBeInTheDocument();
    expect(clip()).not.toHaveAttribute("data-paused-picture");
    // The cameras' files are the monitor's to read.
    expect(
      vi.mocked(fetchVideoManifest).mock.calls.map(([, fp]) => fp),
    ).toEqual([FP]);
    const played = video();
    await at(14.5, true);
    expect(video()).toBeNull();
    // The browser gets its player back.
    expect(played).not.toHaveAttribute("src");
  });

  it("plays a clip that shows whole with none of it cut off", async () => {
    await at(11, true);
    show([{ ...CITY, framing: WHOLE }]);
    await waitFor(() => expect(video()).not.toBeNull());
    expect(video()).toHaveAttribute("data-fit", "contain");
    expect(video()).not.toHaveAttribute("data-framed");
  });

  it.each([
    ["hides the show beside a clip that shows whole", WHOLE, "rgb(0, 0, 0)"],
    [
      "has nothing beside a clip that fills the frame",
      null,
      "rgba(0, 0, 0, 0)",
    ],
  ])("%s, once the clip has a picture", async (_name, framing, room) => {
    const css = readFileSync(
      join(import.meta.dirname, "../styles/partials/video-monitor.css"),
      "utf8",
    );
    const sheet = document.createElement("style");
    sheet.textContent = css.replaceAll("var(--color-picture-room)", "#000");
    document.head.append(sheet);
    await at(11, true);
    show([{ ...CITY, framing }]);
    await waitFor(() => expect(video()).not.toBeNull());
    const beside = () =>
      getComputedStyle(video() as HTMLVideoElement).backgroundColor;
    // The host's picture of it shows until then.
    expect(beside()).toBe("rgba(0, 0, 0, 0)");
    fireEvent.loadedData(video() as HTMLVideoElement);
    expect(beside()).toBe(room);
    sheet.remove();
  });

  it("plays on through an edit that leaves the clip as it is", async () => {
    await at(11, true);
    const { rerender } = show();
    await waitFor(() => expect(video()).not.toBeNull());
    vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockReturnValue(
      false,
    );
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause");
    await act(async () => {
      rerender(<Picture rows={[{ ...CITY }]} />);
    });
    expect(pause).not.toHaveBeenCalled();
    vi.restoreAllMocks();
  });

  it("puts the exact frame on top once it is drawn for a pause", async () => {
    await at(11, true);
    show();
    await waitFor(() => expect(video()).not.toBeNull());
    let drawn = (_: Blob) => {};
    vi.mocked(drawOverlayPicture).mockReturnValue(
      new Promise((resolve) => {
        drawn = resolve;
      }),
    );
    await at(12.5);
    // Until then the clip itself stays in sight, not the picture of another moment.
    expect(clip()).not.toHaveAttribute("data-paused-picture");
    await act(async () => drawn(new Blob()));
    expect(clip()).toHaveAttribute("data-paused-picture");
    await at(12.6, true);
    expect(clip()).not.toHaveAttribute("data-paused-picture");
  });

  it("stays the host's picture while the clip has no previews", async () => {
    vi.mocked(startVideoPrepare).mockResolvedValue([row(FP, 0)]);
    await at(11, true);
    show();
    expect(await screen.findByRole("img", { name: "city" })).toBeVisible();
    expect(fetchVideoManifest).not.toHaveBeenCalled();
    expect(video()).toBeNull();
  });

  it("asks for no previews without b-roll on this computer, or at a fixed moment", async () => {
    await at(11);
    const { unmount } = show([{ ...CITY, clip: null }]);
    await screen.findByRole("img", { name: "city" });
    unmount();
    show([CITY], 11);
    await screen.findByRole("img", { name: "city" });
    // Only the cameras' own.
    expect(startVideoPrepare).toHaveBeenCalledTimes(2);
    expect(fetchVideoManifest).not.toHaveBeenCalled();
  });

  it("asks for the part that b-roll shows after it was moved in its clip", async () => {
    vi.mocked(fetchVideoManifest).mockResolvedValue(pieces(0));
    await at(11, true);
    const { rerender } = show();
    await waitFor(() => expect(video()?.src).toContain("seg_00000"));
    const asked = vi.mocked(startVideoPrepare).mock.calls.length;

    vi.mocked(fetchVideoManifest).mockResolvedValue(pieces(0, 50));
    await act(async () => {
      rerender(<Picture rows={[{ ...CITY, source_start: 50 }]} />);
    });
    expect(startVideoPrepare).toHaveBeenCalledTimes(asked + 1);
    await waitFor(() => expect(video()?.src).toContain("seg_00005"));

    // Moved in the show, it plays the same part.
    await act(async () => {
      rerender(
        <Picture
          rows={[{ ...CITY, source_start: 50, start_sec: 9, end_sec: 13 }]}
        />,
      );
    });
    expect(startVideoPrepare).toHaveBeenCalledTimes(asked + 1);
  });

  it("reads the list again when a read of it failed during a short build", async () => {
    // Another clip's read goes well at the same moment.
    const other = {
      ...CITY,
      id: "other",
      z: 1,
      clip: { ...CITY.clip, quick_fp: "fp-park" },
    };
    const both = (done: number, state?: "building") => [
      row(FP, done, state),
      row("fp-park", done, state),
    ];
    let city: () => Promise<VideoManifestResponse> = async () => pieces(0);
    vi.mocked(fetchVideoManifest).mockImplementation((_path, fp) =>
      fp === FP ? city() : Promise.resolve(pieces(0)),
    );
    vi.mocked(startVideoPrepare).mockResolvedValue(both(6));
    const src = () => clip()?.querySelector("video")?.src;
    await at(11, true);
    const { rerender } = show([CITY, other]);
    await waitFor(() => expect(src()).toContain("seg_00000"));

    // The first read after the move comes too early, and the next one fails.
    vi.mocked(startVideoPrepare).mockImplementation(async () => {
      city = async () => {
        city = async () => pieces(0, 50);
        throw new Error("busy");
      };
      return both(4, "building");
    });
    vi.mocked(fetchVideoPrepare).mockResolvedValue(both(6));
    await act(async () => {
      rerender(<Picture rows={[{ ...CITY, source_start: 50 }, other]} />);
    });
    await waitFor(() => expect(src()).toContain("seg_00005"), {
      timeout: 3000,
    });
  });

  it("plays after the person has the stopped build go on", async () => {
    vi.mocked(startVideoPrepare).mockResolvedValue([row(FP, 0, "cancelled")]);
    await at(11, true);
    show();
    await screen.findByRole("img", { name: "city" });
    expect(video()).toBeNull();

    vi.mocked(startVideoPrepare).mockResolvedValue([row(FP, 0, "building")]);
    vi.mocked(fetchVideoPrepare).mockResolvedValue([row(FP, 6)]);
    await act(async () => screen.getByText("Try again").click());
    await waitFor(() => expect(video()).not.toBeNull(), { timeout: 3000 });
  });
});
