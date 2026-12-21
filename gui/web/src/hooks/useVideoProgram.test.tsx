import { act, renderHook, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import type { DawStore } from "../state/types";
import { minimalProject } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramView } from "../types/project.generated";
import { ApiError } from "../utils/apiError";
import { sendProgramCommand } from "../video/programCommands";
import { useProgramSession } from "./useProgramSession";
import {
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
const OTHER_PATH = "/episodes/ep-other/episode.sharecut";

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
    useDawStore.setState((s) => ({
      project: s.project
        ? { ...s.project, video: options.program }
        : minimalProject({ video: options.program }),
    }));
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

const pins = () =>
  sent.mock.calls.flatMap(([path, command]) =>
    command.kind === "pin" ? [{ path, ...command.payload }] : [],
  );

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
    programSession: null,
    playheadSec: 0,
    isPlaying: false,
    playheadSeekRevision: 0,
  });
  sent.mockReset();
  sent.mockResolvedValue(REPLY);
});

afterEach(() => {
  localStorage.clear();
});

describe("useVideoProgram", () => {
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
      off.result.current.directTheShow();
      audioOnly.result.current.directTheShow();
    });
    expect(sent).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
  });

  it("directs the show with SetProgramMode auto, reads the shots back from the Program and reviews them", async () => {
    const onSeek = vi.fn();
    sent.mockResolvedValue({
      ...REPLY,
      summary: "Director made 1 switch",
    });
    const { result, rerender } = renderHook(
      ({ program }: { readonly program: ProgramView }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program,
          trackSpeakerById: { "t-host": "Host speaker" },
          onSeek,
        }),
      {
        initialProps: {
          program: programView({ mode: "manual", cameras: TWO_CAMERAS }),
        },
      },
    );

    expect(result.current.visible).toBe(true);
    expect(result.current.directShowCard.visible).toBe(true);
    expect(result.current.angleStrip.items).toHaveLength(4);

    act(() => {
      result.current.directTheShow();
    });
    expect(sent).toHaveBeenCalledWith(PROJECT_PATH, {
      kind: "mode",
      payload: { mode: "auto" },
    });
    await waitFor(() =>
      expect(result.current.notice).toBe("Director made 1 switch"),
    );

    rerender({ program: DIRECTED });
    expect(result.current.directShowCard.visible).toBe(false);
    expect(result.current.shots.map((s) => s.id)).toEqual(["shot-1", "shot-2"]);
    expect(result.current.reviewQueue?.unreviewedCount).toBe(2);
    expect(result.current.inspector.speakerName).toBe("Host speaker");

    act(() => {
      result.current.jumpNextUnreviewed();
    });
    expect(onSeek).toHaveBeenCalledWith(0);
    expect(result.current.activeShot?.id).toBe("shot-1");

    act(() => {
      result.current.markShotReviewed("shot-1");
    });
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "review",
      payload: { shot_ids: ["shot-1"] },
    });
    act(() => {
      result.current.markAllReviewed();
    });
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "review",
      payload: {},
    });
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

  it("records a live pin as one PinShot when Esc ends it", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result } = renderProgram(transport);

    act(() => {
      expect(result.current.handleSwitchKey({ code: "Digit2", key: "2" })).toBe(
        true,
      );
    });
    expect(result.current.hasActivePin).toBe(true);
    expect(sent).not.toHaveBeenCalled();

    transport.tick(11);
    act(() => {
      expect(
        result.current.handleSwitchKey({ code: "Escape", key: "Escape" }),
      ).toBe(true);
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
    ]);
    expect(
      result.current.handleSwitchKey({
        code: "Digit1",
        isTextInputFocused: true,
      }),
    ).toBe(false);
  });

  it("ends the pin at the last second played when Stop rewinds the playhead", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    transport.stop(2);
    rerender({ playing: false });

    expect(result.current.hasActivePin).toBe(false);
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
    ]);
  });

  it("ends the pin on pause at the last second played", () => {
    const transport = fakeTransport({ playheadSec: 12 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    transport.tick(15);
    transport.pause();
    rerender({ playing: false });
    expect(result.current.hasActivePin).toBe(false);
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-1", start: 12, end: 15 },
    ]);
  });

  it("never lets a pin span a forward seek", () => {
    const transport = fakeTransport({ playheadSec: 10 });
    const { result } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(12);
    transport.seek(300);
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 10, end: 12 },
    ]);
    expect(result.current.hasActivePin).toBe(false);

    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    transport.tick(304);
    act(() => {
      result.current.endLivePin();
    });
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 10, end: 12 },
      { path: PROJECT_PATH, cam: "cam-1", start: 300, end: 304 },
    ]);
  });

  it("ends the pin on a backward seek and says nothing before the reply", () => {
    sent.mockReturnValue(new Promise(() => undefined));
    const transport = fakeTransport({ playheadSec: 8 });
    const { result } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(9);
    transport.seek(3);

    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 9 },
    ]);
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.notice).toBeNull();
  });

  it("ends the pin when the playhead jumps back without a seek", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(9);
    transport.tick(4);
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 9 },
    ]);
  });

  it("sends an open pin when the panel unmounts", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result, unmount } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    unmount();
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
    ]);
  });

  it("sends an open pin against its own episode when the path changes, and never brings it back", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    rerender({ playing: true, projectPath: OTHER_PATH });
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
    ]);
    expect(result.current.hasActivePin).toBe(false);

    rerender({ playing: true, projectPath: PROJECT_PATH });
    expect(result.current.hasActivePin).toBe(false);
    transport.tick(14);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    transport.tick(16);
    act(() => {
      result.current.endLivePin();
    });
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
      { path: PROJECT_PATH, cam: "cam-1", start: 14, end: 16 },
    ]);
  });

  it("sends the pin once against the old path when a project switch stops playback first", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    transport.stop(0);
    rerender({ playing: false, projectPath: OTHER_PATH });
    expect(pins()).toEqual([
      { path: PROJECT_PATH, cam: "cam-2", start: 8, end: 11 },
    ]);
  });

  it("drops an open pin without a send when the video goes away, for good", () => {
    const transport = fakeTransport({ playheadSec: 8 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    rerender({ playing: true, program: null });
    expect(result.current.hasActivePin).toBe(false);
    transport.stop(0);
    rerender({ playing: false, program: DIRECTED });
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.notice).toBeNull();
    expect(sent).not.toHaveBeenCalled();
  });

  it("keeps the server's message and no success notice when a pin is refused", async () => {
    sent.mockRejectedValueOnce(new Error("Camera cam-2 has no media here"));
    const transport = fakeTransport({ playheadSec: 8 });
    const { result } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    act(() => {
      result.current.endLivePin();
    });
    await waitFor(() =>
      expect(result.current.error).toBe("Camera cam-2 has no media here"),
    );
    expect(result.current.notice).not.toBe("Pinned live switch.");
    expect(result.current.hasActivePin).toBe(false);
  });

  it("words a reply that changed nothing, a comment lock, and a queued send", async () => {
    const program = programView({
      cameras: TWO_CAMERAS,
      shots: [programShot("s1", 0, 5, "cam-1", { source: "pinned" })],
    });
    const transport = fakeTransport({ playheadSec: 8 });
    const { result } = renderProgram(transport, { program });

    sent.mockResolvedValueOnce({ ...REPLY, changed: false });
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(11);
    act(() => {
      result.current.endLivePin();
    });
    await waitFor(() =>
      expect(result.current.notice).toBe("That switch is already pinned."),
    );

    sent.mockResolvedValueOnce({
      ...REPLY,
      changed: false,
      summary: "Resolve the comment to free s1",
      stillLocked: ["s1"],
    });
    act(() => {
      result.current.toggleShotPin("s1");
    });
    await waitFor(() =>
      expect(result.current.notice).toBe("Resolve the comment to free s1"),
    );

    sent.mockResolvedValueOnce({ ...REPLY, changed: false, queued: true });
    act(() => {
      result.current.toggleShotPin("s1");
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
    expect(result.current.notice).toBe("Resolve the comment to free s1");
  });

  it("pins by time from a paused key and makes distinct manual shots in an empty Program", () => {
    const program = programView({
      mode: "manual",
      cameras: [
        programCamera("cam-1", { wide: true }),
        ...TWO_CAMERAS.slice(1),
      ],
      shots: [],
    });
    const transport = fakeTransport({ isPlaying: false });
    const { result } = renderProgram(transport, { program });
    for (const [sec, code] of [
      [0, "Digit1"],
      [4, "Digit2"],
      [12, "KeyW"],
    ] as const) {
      transport.tick(sec);
      act(() => {
        result.current.handleSwitchKey({ code });
      });
    }
    expect(sent.mock.calls.map(([, command]) => command)).toEqual([
      { kind: "pin", payload: { cam: "cam-1", start: 0 } },
      { kind: "pin", payload: { cam: "cam-2", start: 4 } },
      { kind: "pin", payload: { cam: "cam-1", start: 12 } },
    ]);
  });

  it("pins a paused key from the playhead, not into the shot a live pin just made", () => {
    const transport = fakeTransport({ playheadSec: 4 });
    const { result, rerender } = renderProgram(transport);
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    transport.tick(8);
    transport.pause();
    rerender({ playing: false });
    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    expect(sent.mock.calls.map(([, command]) => command)).toEqual([
      { kind: "pin", payload: { cam: "cam-2", start: 4, end: 8 } },
      { kind: "pin", payload: { cam: "cam-1", start: 8 } },
    ]);
  });

  it("selects the shot the reply names even when an earlier pin overlaps its start", async () => {
    const before = programView({
      mode: "manual",
      cameras: TWO_CAMERAS,
      shots: [
        programShot("shot-old", 1, 3.000001, "cam-1", { source: "pinned" }),
        programShot("shot-9", 3.000001, 9, "cam-1"),
      ],
    });
    const after = programView({
      mode: "manual",
      cameras: TWO_CAMERAS,
      shots: [
        programShot("shot-old", 1, 3.000001, "cam-1", { source: "pinned" }),
        programShot("shot-new", 3.000001, 9, "cam-2", { source: "pinned" }),
      ],
    });
    sent.mockResolvedValueOnce({ ...REPLY, shotId: "shot-new" });
    fakeTransport({ playheadSec: 3.0000006, isPlaying: false });
    const { result, rerender } = renderHook(
      ({ program }: { readonly program: ProgramView }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program,
        }),
      { initialProps: { program: before } },
    );
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    await waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    rerender({ program: after });
    await waitFor(() => expect(result.current.activeShot?.id).toBe("shot-new"));
  });

  it("does not let a shot id that never shows up steal a later selection", async () => {
    const view = (...ids: string[]) =>
      programView({
        mode: "manual",
        cameras: TWO_CAMERAS,
        shots: ids.map((id, i) => programShot(id, i * 5, i * 5 + 5, "cam-1")),
      });
    sent.mockResolvedValueOnce({ ...REPLY, shotId: "ghost" });
    fakeTransport({ playheadSec: 1, isPlaying: false });
    const { result, rerender } = renderHook(
      ({ program }: { readonly program: ProgramView }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program,
        }),
      { initialProps: { program: view("a", "b") } },
    );
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    await waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    rerender({ program: view("a", "b", "c") });
    rerender({ program: view("a", "b", "ghost") });
    expect(result.current.activeShot?.id).toBe("a");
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
      result.current.selectShot("s2");
    });
    expect(result.current.activeShot?.id).toBe("s2");
    rerender({ program: view("s1") });
    expect(result.current.activeShot?.id).toBe("s1");
    rerender({ program: view("s1", "s2") });
    expect(result.current.activeShot?.id).toBe("s1");
  });

  it("keeps Keep manual per episode in storage and waits for unsynced cameras", () => {
    const waiting = programView({
      mode: "manual",
      cameras: [
        programCamera("cam-1"),
        programCamera("cam-2", { synced: false }),
      ],
    });
    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoProgram({
          enabled: true,
          projectPath: path,
          program: waiting,
        }),
      { initialProps: { path: PROJECT_PATH } },
    );
    expect(result.current.directShowCard.hiddenReason).toBe("waiting_for_sync");
    expect(result.current.angleStrip.items[1]?.disabled).toBe(true);

    const ready = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: programView({ mode: "manual", cameras: TWO_CAMERAS }),
      }),
    );
    expect(ready.result.current.directShowCard.visible).toBe(true);
    act(() => {
      ready.result.current.dismissCard();
    });
    expect(sent).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(1);
    expect(ready.result.current.directShowCard.hiddenReason).toBe("dismissed");
    expect(ready.result.current.notice).toBe("Manual camera selection active.");

    rerender({ path: "/episodes/other/episode.sharecut" });
    expect(result.current.directShowCard.hiddenReason).toBe("waiting_for_sync");
  });

  it("refuses an unsynced key press without sending", () => {
    const program = programView({
      mode: "manual",
      cameras: [
        programCamera("cam-1", { synced: false }),
        programCamera("cam-2", { label: "Guest" }),
      ],
      shots: [programShot("shot-1", 0, 5, "cam-2", { source: "pinned" })],
    });
    fakeTransport({ playheadSec: 8, isPlaying: true });
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program,
      }),
    );

    act(() => {
      expect(result.current.handleSwitchKey({ code: "Digit1", key: "1" })).toBe(
        true,
      );
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.notice).toContain("still syncing");
    expect(sent).not.toHaveBeenCalled();
  });

  it("pins and unpins a shot through SetShotAngle and UnpinShots", () => {
    const program = programView({
      cameras: TWO_CAMERAS,
      shots: [
        programShot("shot-1", 0, 5, "cam-1", { also: ["cam-2"], layout: 2 }),
        programShot("shot-2", 5, 10, "cam-2", { source: "pinned" }),
      ],
    });
    const { result } = renderHook(() =>
      useVideoProgram({ enabled: true, projectPath: PROJECT_PATH, program }),
    );

    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-1", also: ["cam-2"] },
    });
    act(() => {
      result.current.toggleShotPin("shot-2");
    });
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "unpin",
      payload: { shot_ids: ["shot-2"] },
    });
  });

  it("shows the server's refusal and the comment lock it reports", async () => {
    const program = programView({
      cameras: TWO_CAMERAS,
      shots: [programShot("shot-1", 0, 5, "cam-1", { source: "pinned" })],
    });
    const { result } = renderHook(() =>
      useVideoProgram({ enabled: true, projectPath: PROJECT_PATH, program }),
    );

    sent.mockResolvedValueOnce({
      ...REPLY,
      switchCount: 1,
      summary: "Director made 1 switch. Resolve the comment to free shot-1",
      stillLocked: ["shot-1"],
    });
    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    await waitFor(() =>
      expect(result.current.notice).toBe(
        "Director made 1 switch. Resolve the comment to free shot-1",
      ),
    );

    sent.mockRejectedValueOnce(new Error("Camera cam-2 has no media here"));
    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    await waitFor(() =>
      expect(result.current.error).toBe("Camera cam-2 has no media here"),
    );
    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    expect(result.current.error).toBeNull();
  });

  it("marks the shot a send names as saving until the reply and clears it after", async () => {
    let resolve: (value: typeof REPLY) => void = () => undefined;
    sent.mockReturnValueOnce(
      new Promise<typeof REPLY>((r) => {
        resolve = r;
      }),
    );
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
      }),
    );
    expect(result.current.inFlightShotId).toBeNull();
    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    expect(result.current.inFlightShotId).toBe("shot-1");
    await act(async () => {
      resolve(REPLY);
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.inFlightShotId).toBeNull());
  });

  it("tells the host a shot changed after an edit, in the toast, and drops the selection", async () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    sent.mockRejectedValueOnce(
      new ApiError("No shot shot-2.", "shot_not_found", 400),
    );
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
      }),
    );
    act(() => {
      result.current.selectShot("shot-2");
    });
    act(() => {
      result.current.toggleShotPin("shot-2");
    });
    await waitFor(() =>
      expect(announce).toHaveBeenCalledWith(
        "That shot changed after an edit. Pick it again.",
        { tone: "error" },
      ),
    );
    expect(result.current.error).toBe(
      "That shot changed after an edit. Pick it again.",
    );
    expect(result.current.activeShot?.id).toBe("shot-1");
  });

  it("says a queued camera change waits for the connection and leaves no notice", async () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    sent.mockResolvedValueOnce({ ...REPLY, changed: false, queued: true });
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        program: DIRECTED,
      }),
    );
    act(() => {
      result.current.toggleShotPin("shot-1");
    });
    await waitFor(() =>
      expect(announce).toHaveBeenCalledWith(
        "Camera change queued. Reconnect to send it.",
      ),
    );
    expect(result.current.notice).toBeNull();
    expect(result.current.error).toBeNull();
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
      result.current.selectShot("shot-1");
    });
    expect(result.current.activeShot?.id).toBe("shot-1");
  });
});
