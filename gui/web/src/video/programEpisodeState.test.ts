import { describe, expect, it } from "vitest";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramReply } from "./programCommands";
import {
  createUiState,
  extractEpisodeProgramShotIds,
  reduceEndLivePin,
  reduceSwitchIntent,
  replyNotice,
  reviewCommand,
  togglePinCommand,
} from "./programEpisodeState";

const PROGRAM = programView({
  cameras: [
    programCamera("camA", { label: "Host" }),
    programCamera("camB", { label: "Guest" }),
    programCamera("camC", { label: "Third", synced: false }),
  ],
  shots: [
    programShot("s1", 0, 5, "camA"),
    programShot("s2", 5, 10, "camB", { source: "pinned" }),
  ],
});

const state = (isPlaying: boolean) =>
  createUiState("/ep/episode.sharecut", true, isPlaying);
const digit = (i: number) =>
  ({ kind: "pin_camera", cameraIndex: i, digit: i + 1 }) as const;
const reply = (over: Partial<ProgramReply> = {}): ProgramReply => ({
  changed: true,
  switchCount: 2,
  summary: "Director made 2 switches",
  stillLocked: [],
  ...over,
});

describe("reduceSwitchIntent", () => {
  it("paused digit re-angles the shot under the playhead and selects it", () => {
    const step = reduceSwitchIntent(state(false), digit(1), 2, PROGRAM);
    expect(step.send).toEqual({
      kind: "angle",
      payload: { shot_id: "s1", cam: "camB" },
    });
    expect(step.state.selectedShotId).toBe("s1");
  });

  it("playing digit starts a live pin and the next key sends the closed span", () => {
    const started = reduceSwitchIntent(state(true), digit(1), 2, PROGRAM);
    expect(started.send).toBeNull();
    expect(started.state.switchState.activeLivePin?.pick.cam).toBe("camB");
    const closed = reduceSwitchIntent(
      started.state,
      { kind: "pin_wide" },
      4,
      programView({ cameras: [programCamera("camA", { wide: true })] }),
    );
    expect(closed.send).toEqual({
      kind: "pin",
      payload: { cam: "camB", start: 2, end: 4 },
    });
  });

  it("tells the host why a press was refused and sends nothing", () => {
    const unsynced = reduceSwitchIntent(state(false), digit(2), 2, PROGRAM);
    expect(unsynced.send).toBeNull();
    expect(unsynced.state.notice).toBe("Third is still syncing.");
    const preview = reduceSwitchIntent(
      state(false),
      { kind: "preview_camera", cameraIndex: 2, digit: 3 },
      2,
      PROGRAM,
    );
    expect(preview.state.notice).toBe("Third is still syncing.");
    expect(preview.state.switchState.previewCameraIndex).toBeNull();
    const gap = reduceSwitchIntent(state(false), digit(0), 40, PROGRAM);
    expect(gap.send).toBeNull();
    expect(gap.state.notice).toBe(
      "Move the playhead onto a shot to change its angle.",
    );
    const wide = reduceSwitchIntent(
      state(false),
      { kind: "pin_wide" },
      2,
      PROGRAM,
    );
    expect(wide.state.notice).toBe("No synced wide camera is set.");
    const grid = reduceSwitchIntent(
      state(false),
      { kind: "pin_grid" },
      2,
      programView({ cameras: [programCamera("camA")] }),
    );
    expect(grid.state.notice).toBe("A grid needs at least 2 synced cameras.");
    const missing = reduceSwitchIntent(
      state(false),
      { kind: "camera_out_of_range", cameraIndex: 4, digit: 5, cameraCount: 3 },
      2,
      PROGRAM,
    );
    expect(missing.state.notice).toBe(
      "Camera 5 is not configured (3 available).",
    );
  });

  it("previews a synced camera and clears the preview", () => {
    const shown = reduceSwitchIntent(
      state(false),
      { kind: "preview_camera", cameraIndex: 1, digit: 2 },
      2,
      PROGRAM,
    );
    expect(shown.state.switchState.previewCameraIndex).toBe(1);
    expect(shown.state.notice).toBe("Previewing Guest (Esc to clear).");
    const cleared = reduceSwitchIntent(
      shown.state,
      { kind: "clear_preview" },
      2,
      PROGRAM,
    );
    expect(cleared.state.switchState.previewCameraIndex).toBeNull();
    expect(cleared.state.notice).toBeNull();
  });

  it("drops a live pin the playhead has moved behind instead of throwing", () => {
    const started = reduceSwitchIntent(state(true), digit(1), 8, PROGRAM);
    const after = reduceSwitchIntent(started.state, digit(0), 3, PROGRAM);
    expect(after.send).toBeNull();
    expect(after.state.switchState.activeLivePin?.pick.cam).toBe("camA");
    expect(after.state.switchState.activeLivePin?.startedAtSec).toBe(3);
  });

  it("closes a live pin that outlived playback instead of acting on the press", () => {
    const started = reduceSwitchIntent(state(true), digit(1), 2, PROGRAM);
    const paused = {
      ...started.state,
      switchState: { ...started.state.switchState, isPlaying: false },
    };
    const step = reduceSwitchIntent(paused, digit(0), 6, PROGRAM);
    expect(step.send).toEqual({
      kind: "pin",
      payload: { cam: "camB", start: 2, end: 6 },
    });
    expect(step.state.switchState.activeLivePin).toBeNull();
  });
});

describe("reduceEndLivePin", () => {
  it("sends the pinned span and says the pin ended", () => {
    const started = reduceSwitchIntent(state(true), digit(0), 1, PROGRAM);
    const ended = reduceEndLivePin(started.state, 4);
    expect(ended.send).toEqual({
      kind: "pin",
      payload: { cam: "camA", start: 1, end: 4 },
    });
    expect(ended.state.notice).toBe("Ended live pin.");
    expect(reduceEndLivePin(ended.state, 9).send).toBeNull();
  });

  it("sends nothing for a pin ended where it began", () => {
    const started = reduceSwitchIntent(state(true), digit(0), 1, PROGRAM);
    const ended = reduceEndLivePin(started.state, 1);
    expect(ended.send).toBeNull();
    expect(ended.state.switchState.activeLivePin).toBeNull();
  });
});

describe("shot commands", () => {
  it("marks explicit ids reviewed, all unreviewed auto shots, or nothing", () => {
    expect(reviewCommand(PROGRAM.shots, ["s1"])).toEqual({
      kind: "review",
      payload: { shot_ids: ["s1"] },
    });
    expect(reviewCommand(PROGRAM.shots)).toEqual({
      kind: "review",
      payload: { shot_ids: ["s1"] },
    });
    expect(
      reviewCommand([programShot("s1", 0, 5, "camA", { reviewed: true })]),
    ).toBeNull();
  });

  it("pins an auto shot at its own angle and unpins a pinned one", () => {
    expect(
      togglePinCommand(
        programShot("s1", 0, 5, "camA", { also: ["camB"], layout: 2 }),
      ),
    ).toEqual({
      kind: "angle",
      payload: { shot_id: "s1", cam: "camA", also: ["camB"] },
    });
    expect(
      togglePinCommand(programShot("s2", 5, 10, "camB", { source: "pinned" })),
    ).toEqual({ kind: "unpin", payload: { shot_ids: ["s2"] } });
  });
});

describe("replyNotice", () => {
  it("stays silent when nothing changed", () => {
    expect(
      replyNotice(
        { kind: "mode", payload: { mode: "auto" } },
        reply({ changed: false }),
      ),
    ).toBeNull();
  });

  it("uses the server summary for the director and for a comment lock", () => {
    expect(
      replyNotice({ kind: "mode", payload: { mode: "auto" } }, reply()),
    ).toBe("Director made 2 switches");
    expect(
      replyNotice(
        { kind: "unpin", payload: { shot_ids: ["s2"] } },
        reply({
          summary: "Director made 2 switches. Resolve the comment to free s2",
          stillLocked: ["s2"],
        }),
      ),
    ).toBe("Director made 2 switches. Resolve the comment to free s2");
  });

  it("describes the other edits in plain words", () => {
    const say = (command: Parameters<typeof replyNotice>[0]) =>
      replyNotice(command, reply());
    expect(say({ kind: "mode", payload: { mode: "manual" } })).toBe(
      "Manual camera selection active.",
    );
    expect(
      say({ kind: "pin", payload: { cam: "camA", start: 0, end: 1 } }),
    ).toBe("Pinned live switch.");
    expect(
      say({ kind: "angle", payload: { shot_id: "s1", cam: "camA" } }),
    ).toBe("Updated shot angle.");
    expect(say({ kind: "unpin", payload: { shot_ids: ["s1"] } })).toBe(
      "Unpinned shot.",
    );
    expect(say({ kind: "review", payload: { shot_ids: ["s1"] } })).toBe(
      "Marked shot reviewed.",
    );
    expect(say({ kind: "review", payload: { shot_ids: ["s1", "s2"] } })).toBe(
      "All director switches reviewed.",
    );
  });
});

describe("extractEpisodeProgramShotIds", () => {
  it("lists distinct trimmed ids and tolerates no video", () => {
    expect(extractEpisodeProgramShotIds(null)).toEqual([]);
    expect(
      extractEpisodeProgramShotIds({
        video: programView({
          shots: [
            programShot(" s1 ", 0, 1, "camA"),
            programShot("s1", 1, 2, "camA"),
            programShot("", 2, 3, "camA"),
          ],
        }),
      }),
    ).toEqual(["s1"]);
  });
});
