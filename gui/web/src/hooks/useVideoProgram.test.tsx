import { act, renderHook } from "@testing-library/react";
import * as fc from "fast-check";
import { useLayoutEffect } from "react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { useDawStore } from "../state/dawStore";
import type { DawStore } from "../state/types";
import { minimalProject } from "../test/fixtures";
import {
  programCamera,
  programOverlay,
  programShot,
  programView,
} from "../test/programFixtures";
import type {
  ProgramOverlayView,
  ProgramView,
} from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
import { useProgramSession } from "./useProgramSession";
import {
  nextOverlayIdAt,
  type UseVideoProgramOptions,
  useVideoProgram as useVideoProgramHook,
} from "./useVideoProgram";

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-program/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const REPLY = {
  changed: true,
  switchCount: 2,
  summary: "",
  stillLocked: [],
  queued: false,
  shotId: null,
  historyHead: null,
};

function fakeTransport(
  start: { playheadSec?: number; isPlaying?: boolean } = {},
) {
  const set = (patch: Partial<DawStore>) =>
    act(() => useDawStore.setState(patch));
  const revision = () => useDawStore.getState().playheadSeekRevision;
  set({
    playheadSec: start.playheadSec ?? 0,
    isPlaying: start.isPlaying ?? true,
  });
  return {
    playhead: () => useDawStore.getState().playheadSec,
    tick: (sec: number) => set({ playheadSec: sec }),
    pause: () => set({ isPlaying: false }),
    seek: (sec: number) =>
      set({ playheadSec: sec, playheadSeekRevision: revision() + 1 }),
    stop: (to: number) =>
      set({
        isPlaying: false,
        playheadSec: to,
        playheadSeekRevision: revision() + 1,
      }),
  };
}

type Transport = ReturnType<typeof fakeTransport>;

type HarnessProps = Partial<UseVideoProgramOptions> & {
  readonly playing?: boolean;
};

function useVideoProgram(options: UseVideoProgramOptions) {
  useProgramSession(options.projectPath);
  useLayoutEffect(() => {
    const { project, setProject } = useDawStore.getState();
    if (project) setProject({ ...project, video: options.program });
    else
      useDawStore.setState({
        project: minimalProject({ video: options.program }),
      });
  }, [options.program]);
  return useVideoProgramHook(options);
}

function renderProgram(
  _transport: Transport,
  extra: Partial<UseVideoProgramOptions> = {},
) {
  return renderHook(
    ({ playing: _playing, ...rest }: HarnessProps) =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
        ...extra,
        ...rest,
      }),
    { initialProps: {} as HarnessProps },
  );
}

const TWO_CAMERAS = [
  programCamera("cam-1", { label: "Host", follows_track_id: "t-host" }),
  programCamera("cam-2", { label: "Guest", follows_track_id: "t-guest" }),
];
const DIRECTED = programView({
  mode: "auto",
  cameras: TWO_CAMERAS,
  shots: [
    programShot("shot-1", 0, 5, "cam-1"),
    programShot("shot-2", 5, 10, "cam-2"),
  ],
});

beforeEach(() => {
  localStorage.clear();
  useDawStore.setState({
    project: null,
    selection: null,
    programSession: null,
    playheadSec: 0,
    isPlaying: false,
    playheadSeekRevision: 0,
    sourcePreview: null,
    sourcePreviewPositionSec: null,
  });
  sent.mockReset();
  sent.mockResolvedValue(REPLY);
});

afterEach(() => {
  localStorage.clear();
});

describe("useVideoProgram", () => {
  it("marks the camera the host shows where no shot covers the playhead", () => {
    const { result } = renderProgram(fakeTransport({ playheadSec: 2 }), {
      program: programView({
        cameras: TWO_CAMERAS,
        shots: [programShot("shot-2", 5, 10, "cam-2")],
      }),
    });
    expect(
      result.current.angleStrip.items
        .filter((item) => item.isActive)
        .map((item) => item.id),
    ).toEqual(["cam-2"]);
  });

  it("lights the camera a Hear preview shows, and leaves the shot at the playhead", () => {
    const { result } = renderProgram(
      fakeTransport({ playheadSec: 2, isPlaying: false }),
    );
    const lit = () =>
      result.current.angleStrip.items
        .filter((item) => item.tileKind === "camera" && item.isActive)
        .map((item) => item.id);
    const store = () => useDawStore.getState();

    act(() =>
      store().beginSourcePreview({
        ownerId: "pending:cut",
        media: { kind: "rendered", url: "blob:x" },
        startSec: 0,
        endSec: 4,
        places: [{ atSec: 0, showSec: 6 }],
      }),
    );
    expect(lit()).toEqual(["cam-2"]);
    expect(result.current.activeShot?.id).toBe("shot-1");

    act(() => store().releaseSourcePreview("pending:cut"));
    expect(lit()).toEqual(["cam-1"]);
  });

  it("lights Grid while a Hear preview shows a 2-up shot", () => {
    const { result } = renderProgram(
      fakeTransport({ playheadSec: 2, isPlaying: false }),
      {
        program: programView({
          cameras: TWO_CAMERAS,
          shots: [
            programShot("shot-1", 0, 5, "cam-1"),
            programShot("shot-2", 5, 10, "cam-2", { layout: 2 }),
          ],
        }),
      },
    );
    const lit = () =>
      result.current.angleStrip.items
        .filter((item) => item.isActive)
        .map((item) => item.id);

    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:cut",
        media: { kind: "rendered", url: "blob:x" },
        startSec: 0,
        endSec: 4,
        places: [{ atSec: 0, showSec: 6 }],
      }),
    );
    expect(lit()).toContain("layout:grid");
    expect(lit()).not.toContain("cam-1");
  });

  it("lights the camera the picture comes to where a Hear preview is in a gap", () => {
    const { result } = renderProgram(
      fakeTransport({ playheadSec: 2, isPlaying: false }),
      {
        program: programView({
          cameras: TWO_CAMERAS,
          shots: [
            programShot("shot-1", 0, 5, "cam-1"),
            programShot("shot-2", 8, 10, "cam-2"),
          ],
        }),
      },
    );

    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:cut",
        media: { kind: "rendered", url: "blob:x" },
        startSec: 0,
        endSec: 4,
        places: [{ atSec: 0, showSec: 6 }],
      }),
    );
    expect(
      result.current.angleStrip.items
        .filter((item) => item.isActive)
        .map((item) => item.id),
    ).toEqual(["cam-2"]);
  });

  it("keeps a selected shot lit during a Hear preview", () => {
    const { result } = renderProgram(
      fakeTransport({ playheadSec: 2, isPlaying: false }),
    );

    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      result.current.selectShot("shot-1");
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:cut",
        media: { kind: "rendered", url: "blob:x" },
        startSec: 0,
        endSec: 4,
        places: [{ atSec: 0, showSec: 6 }],
      });
    });
    expect(
      result.current.angleStrip.items
        .filter((item) => item.isActive)
        .map((item) => item.id),
    ).toEqual(["cam-1"]);
  });

  it("changes the lit camera when the delayed sound reaches the next shot", () => {
    onTestFinished(
      bindPlaybackClock(
        () => null,
        () => ({ baseLatency: 0, outputLatency: 0.4 }) as AudioContext,
      ),
    );
    const transport = fakeTransport({ playheadSec: 4, isPlaying: false });
    const { result } = renderProgram(transport);
    const lit = () =>
      result.current.angleStrip.items
        .filter((item) => item.isActive)
        .map((item) => item.id);

    act(() => useDawStore.setState({ isPlaying: true }));
    transport.tick(5.2);
    expect(lit()).toEqual(["cam-1"]);
    transport.tick(5.6);
    expect(lit()).toEqual(["cam-2"]);
  });

  it("stays inactive with no sends or storage reads when disabled, guest-scoped, blank or audio-only", () => {
    const off = renderHook(() =>
      useVideoProgram({
        enabled: false,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
      }),
    );
    renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: "share:tok-1",
        program: DIRECTED,
      }),
    );
    renderHook(() =>
      useVideoProgram({ enabled: true, projectPath: "   ", program: DIRECTED }),
    );
    const audioOnly = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: null,
      }),
    );

    expect(off.result.current.visible).toBe(false);
    expect(audioOnly.result.current.visible).toBe(false);
    act(() => {
      off.result.current.setProgramMode("auto");
      audioOnly.result.current.setProgramMode("auto");
    });
    expect(sent).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
  });

  it("changes the mode only when it differs from the Program and says nothing for a no-op reply", async () => {
    sent.mockResolvedValue({ ...REPLY, changed: false });
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
      }),
    );

    act(() => {
      result.current.setProgramMode("auto");
    });
    expect(sent).not.toHaveBeenCalled();
    act(() => {
      result.current.setProgramMode("manual");
    });
    expect(sent).toHaveBeenCalledWith(PROJECT_PATH, {
      kind: "mode",
      payload: { mode: "manual" },
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.notice).toBeNull();
  });

  it("drops a selection whose shot is gone so it does not come back", () => {
    const view = (...ids: string[]) =>
      programView({
        mode: "manual",
        cameras: TWO_CAMERAS,
        shots: ids.map((id, i) => programShot(id, i * 5, i * 5 + 5, "cam-1")),
      });
    const { result, rerender } = renderHook(
      ({ program }: { readonly program: ProgramView }) =>
        useVideoProgram({ enabled: true, projectPath: PROJECT_PATH, program }),
      { initialProps: { program: view("s1", "s2") } },
    );
    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      result.current.selectShot("s2");
    });
    expect(result.current.activeShot?.id).toBe("s2");
    rerender({ program: view("s1") });
    expect(result.current.activeShot?.id).toBe("s1");
    rerender({ program: view("s1", "s2") });
    expect(result.current.activeShot?.id).toBe("s1");
  });

  it("holds back a camera that isn't in sync", () => {
    const waiting = programView({
      mode: "manual",
      cameras: [
        programCamera("cam-1"),
        programCamera("cam-2", { synced: false }),
      ],
    });
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: waiting,
      }),
    );
    expect(result.current.angleStrip.items[1]?.disabled).toBe(true);
  });

  it("selects a shot through the store and seeks to it", () => {
    const onSeek = vi.fn();
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
        onSeek,
      }),
    );
    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      result.current.selectShot("shot-2");
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "shot-2",
    });
    expect(onSeek).toHaveBeenCalledWith(5);
  });

  it("follows the shot under the playhead when nothing is selected and has none in a gap", () => {
    const transport = fakeTransport({ playheadSec: 2, isPlaying: false });
    const { result } = renderProgram(transport);
    expect(result.current.activeShot?.id).toBe("shot-1");
    transport.tick(7);
    expect(result.current.activeShot?.id).toBe("shot-2");
    transport.tick(60);
    expect(result.current.activeShot).toBeNull();
    expect(result.current.inspector.title).toBe("No shot at the playhead");
    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      result.current.selectShot("shot-1");
    });
    expect(result.current.activeShot?.id).toBe("shot-1");
  });
});

function referenceNextOverlayId(
  overlays: readonly ProgramOverlayView[],
  playheadSec: number,
  selectedId: string | null,
): string | null {
  const ahead = overlays.filter(({ end }) => end > playheadSec);
  const selected = ahead.find(
    ({ id, start }) => id === selectedId && start <= playheadSec,
  );
  return (selected ?? ahead[0] ?? overlays.at(-1))?.id ?? null;
}

describe("nextOverlayIdAt parity", () => {
  it("handles empty overlays, NaN playhead, past-all overlays, and duplicate IDs", () => {
    expect(nextOverlayIdAt([], 5, null)).toBeNull();
    const overlays = [
      programOverlay("dup", 0, 3),
      programOverlay("b", 4, 8),
      programOverlay("dup", 5, 10),
    ];
    expect(nextOverlayIdAt(overlays, Number.NaN, "dup")).toBe("dup");
    expect(nextOverlayIdAt(overlays, 20, "dup")).toBe("dup");
    expect(nextOverlayIdAt(overlays, 6, "dup")).toBe("dup");
    expect(nextOverlayIdAt(overlays, 1, "b")).toBe("dup");
    expect(nextOverlayIdAt(overlays, 6, null)).toBe("b");
  });

  it("matches reference filter/find across randomized overlays", async () => {
    const overlayArb = fc.record({
      id: fc.constantFrom("o0", "o1", "o2", "dup", ""),
      start: fc.double({
        min: -5,
        max: 100,
        noNaN: true,
        noDefaultInfinity: true,
      }),
      len: fc.double({
        min: -2,
        max: 20,
        noNaN: true,
        noDefaultInfinity: true,
      }),
    });
    await fc.assert(
      fc.property(
        fc.array(overlayArb, { minLength: 0, maxLength: 35 }),
        fc.double({ min: -10, max: 120, noNaN: true, noDefaultInfinity: true }),
        fc.constantFrom<string | null>(null, "o0", "o1", "dup", "", "missing"),
        (raw, sec, selectedId) => {
          const overlays = raw.map((r) =>
            programOverlay(r.id, r.start, r.start + r.len),
          );
          expect(nextOverlayIdAt(overlays, sec, selectedId)).toBe(
            referenceNextOverlayId(overlays, sec, selectedId),
          );
        },
      ),
      { numRuns: 300 },
    );
  });
});
