import { describe, expect, it } from "vitest";
import { emptyProgramSession } from "../state/programSessionSlice";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramReply } from "./programCommands";
import {
  reduceEndLivePin,
  reduceRangePin,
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

const session = () => emptyProgramSession("/ep/episode.sharecut");
const digit = (i: number) =>
  ({ kind: "pin_camera", cameraIndex: i, digit: i + 1 }) as const;
const reply = (over: Partial<ProgramReply> = {}): ProgramReply => ({
  changed: true,
  switchCount: 2,
  summary: "Director made 2 switches",
  stillLocked: [],
  queued: false,
  shotId: null,
  historyHead: null,
  ...over,
});

describe("reduceSwitchIntent", () => {
  it("paused digit pins that camera from the playhead with no end and selects nothing", () => {
    const step = reduceSwitchIntent(session(), digit(1), 2, PROGRAM, false);
    expect(step.send).toEqual({
      kind: "pin",
      payload: { cam: "camB", start: 2 },
    });
    expect(step.session.reviewShotId).toBeNull();
  });

  it("paused digit in a gap pins from the playhead too", () => {
    const step = reduceSwitchIntent(session(), digit(0), 40, PROGRAM, false);
    expect(step.send).toEqual({
      kind: "pin",
      payload: { cam: "camA", start: 40 },
    });
    expect(step.notice).toBeNull();
  });

  it("playing digit starts a live pin and the next key sends the closed span", () => {
    const started = reduceSwitchIntent(session(), digit(1), 2, PROGRAM, true);
    expect(started.send).toBeNull();
    expect(started.session.livePin?.pick.cam).toBe("camB");
    const closed = reduceSwitchIntent(
      started.session,
      { kind: "pin_wide" },
      4,
      programView({ cameras: [programCamera("camA", { wide: true })] }),
      true,
    );
    expect(closed.send).toEqual({
      kind: "pin",
      payload: { cam: "camB", start: 2, end: 4 },
    });
  });

  it("tells the host why a press was refused and sends nothing", () => {
    const unsynced = reduceSwitchIntent(session(), digit(2), 2, PROGRAM, false);
    expect(unsynced.send).toBeNull();
    expect(unsynced.notice).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
    const preview = reduceSwitchIntent(
      session(),
      { kind: "preview_camera", cameraIndex: 2, digit: 3 },
      2,
      PROGRAM,
      false,
    );
    expect(preview.notice).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
    expect(preview.session.previewIndex).toBeNull();
    // While a job does it, nobody has to.
    for (const intent of [
      digit(2),
      { kind: "preview_camera", cameraIndex: 2, digit: 3 } as const,
    ]) {
      const waiting = reduceSwitchIntent(
        session(),
        intent,
        2,
        { ...PROGRAM, fitting: "Finding where the cameras fit" },
        false,
      );
      expect(waiting.notice).toBe(
        "Third isn't in sync yet. Finding where the cameras fit.",
      );
    }
    const wide = reduceSwitchIntent(
      session(),
      { kind: "pin_wide" },
      2,
      PROGRAM,
      false,
    );
    expect(wide.notice).toBe(
      "No camera shows everyone yet. Set one in Video, Cameras.",
    );
    const grid = reduceSwitchIntent(
      session(),
      { kind: "pin_grid" },
      2,
      programView({ cameras: [programCamera("camA")] }),
      false,
    );
    expect(grid.notice).toBe("A grid needs at least 2 synced cameras.");
    const missing = reduceSwitchIntent(
      session(),
      { kind: "camera_out_of_range", cameraIndex: 4, digit: 5, cameraCount: 3 },
      2,
      PROGRAM,
      false,
    );
    expect(missing.notice).toBe(
      "Camera 5 isn't set up. This show has 3 cameras.",
    );
  });

  it("previews a synced camera without a notice or a send", () => {
    const shown = reduceSwitchIntent(
      session(),
      { kind: "preview_camera", cameraIndex: 1, digit: 2 },
      2,
      PROGRAM,
      false,
    );
    expect(shown.session.previewIndex).toBe(1);
    expect(shown.notice).toBeNull();
    expect(shown.send).toBeNull();
  });
});

describe("reduceRangePin", () => {
  it("pins the picked camera over the span and names a refusal", () => {
    const pinned = reduceRangePin(
      session(),
      digit(1),
      { start: 3, end: 8 },
      PROGRAM,
    );
    expect(pinned.send).toEqual({
      kind: "pin",
      payload: { cam: "camB", start: 3, end: 8 },
    });
    const grid = reduceRangePin(
      session(),
      { kind: "pin_grid" },
      { start: 3, end: 8 },
      PROGRAM,
    );
    expect(grid.send).toEqual({
      kind: "pin",
      payload: { cam: "camA", start: 3, end: 8, also: ["camB"] },
    });
    expect(grid.session.gridLayout).toBe("split_2up");
    const unsynced = reduceRangePin(
      session(),
      digit(2),
      { start: 3, end: 8 },
      PROGRAM,
    );
    expect(unsynced.send).toBeNull();
    expect(unsynced.notice).toBe(
      "Third isn't in sync yet. Sync it in Video, Cameras.",
    );
    const missing = reduceRangePin(
      session(),
      { kind: "camera_out_of_range", cameraIndex: 4, digit: 5, cameraCount: 3 },
      { start: 3, end: 8 },
      PROGRAM,
    );
    expect(missing.send).toBeNull();
    expect(missing.notice).toBe(
      "Camera 5 isn't set up. This show has 3 cameras.",
    );
  });
});

describe("reduceEndLivePin", () => {
  it("sends the pinned span and sets no notice before the reply", () => {
    const started = reduceSwitchIntent(session(), digit(0), 1, PROGRAM, true);
    const ended = reduceEndLivePin(started.session, 4);
    expect(ended.send).toEqual({
      kind: "pin",
      payload: { cam: "camA", start: 1, end: 4 },
    });
    expect(ended.notice).toBeNull();
    expect(reduceEndLivePin(ended.session, 9).send).toBeNull();
  });

  it("sends nothing for a pin ended where it began", () => {
    const started = reduceSwitchIntent(session(), digit(0), 1, PROGRAM, true);
    const ended = reduceEndLivePin(started.session, 1);
    expect(ended.send).toBeNull();
    expect(ended.session.livePin).toBeNull();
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
      payload: {},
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
  it("says what a no-op reply left alone, and nothing for a mode that did not change", () => {
    const noop = (command: Parameters<typeof replyNotice>[0]) =>
      replyNotice(command, reply({ changed: false }));
    expect(noop({ kind: "mode", payload: { mode: "auto" } })).toBeNull();
    expect(
      noop({ kind: "pin", payload: { cam: "camA", start: 0, end: 1 } }),
    ).toBe("That switch is already pinned.");
    expect(
      noop({ kind: "angle", payload: { shot_id: "s1", cam: "camA" } }),
    ).toBe("That shot already shows this angle.");
    expect(noop({ kind: "unpin", payload: { shot_ids: ["s1"] } })).toBe(
      "Nothing to unpin.",
    );
    expect(noop({ kind: "review", payload: {} })).toBe("Already reviewed.");
  });

  it("says nothing for a queued reply, whatever else it holds", () => {
    expect(
      replyNotice(
        { kind: "pin", payload: { cam: "camA", start: 0 } },
        reply({ queued: true, changed: false, stillLocked: ["s1"] }),
      ),
    ).toBeNull();
  });

  it("shows the summary for a comment lock even when nothing changed", () => {
    expect(
      replyNotice(
        { kind: "unpin", payload: { shot_ids: ["s1"] } },
        reply({
          changed: false,
          summary: "Resolve the comment to free s1",
          stillLocked: ["s1"],
        }),
      ),
    ).toBe("Resolve the comment to free s1");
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
    expect(say({ kind: "review", payload: {} })).toBe(
      "All director switches reviewed.",
    );
  });
});
