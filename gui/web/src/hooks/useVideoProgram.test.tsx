import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramView } from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
import { useVideoProgram } from "./useVideoProgram";

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-program/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const REPLY = { changed: true, switchCount: 2, summary: "", stillLocked: [] };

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
      payload: { shot_ids: ["shot-1", "shot-2"] },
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

  it("records a live pin as one PinShot when it ends and ends it when playback stops", async () => {
    let playhead = 8;
    const { result, rerender } = renderHook(
      ({ playing }: { readonly playing: boolean }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program: DIRECTED,
          isPlaying: playing,
          getPlayheadSec: () => playhead,
        }),
      { initialProps: { playing: true } },
    );

    act(() => {
      expect(result.current.handleSwitchKey({ code: "Digit2", key: "2" })).toBe(
        true,
      );
    });
    expect(result.current.hasActivePin).toBe(true);
    expect(sent).not.toHaveBeenCalled();

    playhead = 11;
    act(() => {
      expect(
        result.current.handleSwitchKey({ code: "Escape", key: "Escape" }),
      ).toBe(true);
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(sent).toHaveBeenCalledWith(PROJECT_PATH, {
      kind: "pin",
      payload: { cam: "cam-2", start: 8, end: 11 },
    });

    sent.mockClear();
    playhead = 12;
    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    playhead = 15;
    rerender({ playing: false });
    expect(result.current.hasActivePin).toBe(false);
    expect(sent).toHaveBeenCalledWith(PROJECT_PATH, {
      kind: "pin",
      payload: { cam: "cam-1", start: 12, end: 15 },
    });

    expect(
      result.current.handleSwitchKey({
        code: "Digit1",
        isTextInputFocused: true,
      }),
    ).toBe(false);
  });

  it("selects the pinned shot once the Program shows it", async () => {
    const pinnedProgram = programView({
      mode: "manual",
      cameras: TWO_CAMERAS,
      shots: [
        programShot("shot-1", 0, 8, "cam-1"),
        programShot("shot-3", 8, 11, "cam-2", { source: "pinned" }),
      ],
    });
    const playhead = { current: 8 };
    const playing = renderHook(
      ({ program }: { readonly program: ProgramView }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program,
          isPlaying: true,
          getPlayheadSec: () => playhead.current,
        }),
      { initialProps: { program: DIRECTED } },
    );
    act(() => {
      playing.result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    playhead.current = 11;
    act(() => {
      playing.result.current.endLivePin();
    });
    await waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    playing.rerender({ program: pinnedProgram });
    await waitFor(() =>
      expect(playing.result.current.activeShot?.id).toBe("shot-3"),
    );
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

  it("refuses an unsynced key press without sending, and survives a backward seek during a live pin", () => {
    const program = programView({
      mode: "manual",
      cameras: [
        programCamera("cam-1", { synced: false }),
        programCamera("cam-2", { label: "Guest" }),
        programCamera("cam-3", { label: "Third" }),
      ],
      shots: [
        programShot("shot-1", 0, 5, "cam-2", { source: "pinned" }),
        programShot("shot-2", 5, 10, "cam-3"),
      ],
    });
    let playhead = 8;
    const { result, rerender } = renderHook(
      ({ playing }: { readonly playing: boolean }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          program,
          isPlaying: playing,
          getPlayheadSec: () => playhead,
        }),
      { initialProps: { playing: true } },
    );

    act(() => {
      expect(result.current.handleSwitchKey({ code: "Digit1", key: "1" })).toBe(
        true,
      );
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.notice).toContain("still syncing");

    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    expect(result.current.hasActivePin).toBe(true);
    playhead = 3;
    act(() => {
      result.current.handleSwitchKey({ code: "Digit3", key: "3" });
    });
    expect(result.current.hasActivePin).toBe(true);
    expect(sent).not.toHaveBeenCalled();

    playhead = 3;
    rerender({ playing: false });
    expect(sent).not.toHaveBeenCalled();
    act(() => {
      result.current.handleSwitchKey({ code: "Digit3", key: "3" });
    });
    expect(sent).toHaveBeenLastCalledWith(PROJECT_PATH, {
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-3" },
    });
    expect(result.current.activeShot?.id).toBe("shot-1");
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
      changed: true,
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
});
