import { describe, expect, it } from "vitest";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import {
  applyProgramSwitchIntent,
  buildDirectorReviewQueue,
  closeLivePinAt,
  createProgramSwitchState,
  explainShotAngle,
  markShotsReviewed,
  PROGRAM_GRID_CYCLE,
  type ProgramSwitchKeyIntent,
  resolveProgramSwitchKey,
  stepDirectorReview,
} from "./programSwitchState";

const SAMPLE_SHOTS = [
  programShot("s1", 0, 4, "camA", { source: "pinned" }),
  programShot("s2", 4, 9, "camA", { reviewed: true }),
  programShot("s3", 9, 15, "camB"),
  programShot("s4", 15, 15.4, "camA"),
  programShot("s5", 15.4, 20, "camB"),
];
const THREE = programView({
  cameras: [
    programCamera("camA", { wide: true }),
    programCamera("camB"),
    programCamera("camC", { synced: false }),
    programCamera("camD"),
  ],
  shots: [programShot("s1", 0, 10, "camB"), programShot("s2", 10, 20, "camA")],
});
const PAUSED = createProgramSwitchState({ hasVideo: true, isPlaying: false });
const PLAYING = createProgramSwitchState({ hasVideo: true, isPlaying: true });
const digit = (i: number) =>
  ({ kind: "pin_camera", cameraIndex: i, digit: i + 1 }) as const;

describe("programSwitchState", () => {
  describe("createProgramSwitchState", () => {
    it("initializes defaults and validates inputs", () => {
      expect(PROGRAM_GRID_CYCLE).toEqual(["split_2up", "grid_3up", "grid_4up"]);
      expect(createProgramSwitchState({ hasVideo: true })).toEqual({
        hasVideo: true,
        isPlaying: false,
        activeLivePin: null,
        previewCameraIndex: null,
        activeGridLayout: null,
      });
      expect(
        createProgramSwitchState({
          hasVideo: false,
          isPlaying: true,
          activeGridLayout: "grid_4up",
        }),
      ).toEqual({
        hasVideo: false,
        isPlaying: true,
        activeLivePin: null,
        previewCameraIndex: null,
        activeGridLayout: "grid_4up",
      });

      expect(() =>
        createProgramSwitchState({ hasVideo: "yes" as unknown as boolean }),
      ).toThrow(RangeError);
      expect(() =>
        createProgramSwitchState({
          hasVideo: true,
          isPlaying: 1 as unknown as boolean,
        }),
      ).toThrow(RangeError);
      expect(() =>
        createProgramSwitchState({
          hasVideo: true,
          activeGridLayout: "toString" as unknown as "split_2up",
        }),
      ).toThrow(RangeError);
    });
  });

  describe("resolveProgramSwitchKey", () => {
    it("enforces audio-only sovereignty and modifier/focus guards", () => {
      for (const code of ["Digit1", "KeyW", "KeyG", "Escape"]) {
        expect(
          resolveProgramSwitchKey({
            code,
            hasVideo: false,
            cameraCount: 4,
            hasActiveLivePin: true,
            hasActivePreview: true,
          }),
        ).toEqual({ handled: false, intent: null });
      }
      for (const guard of [
        { isTextInputFocused: true },
        { ctrlKey: true },
        { metaKey: true },
        { repeat: true },
      ]) {
        expect(
          resolveProgramSwitchKey({
            code: "Digit1",
            hasVideo: true,
            cameraCount: 4,
            ...guard,
          }),
        ).toEqual({ handled: false, intent: null });
      }
    });

    it("maps physical Digit1..Digit9 AZERTY-safely using event.code only", () => {
      const azertyKeys = ["&", "é", '"', "'", "(", "-", "è", "_", "ç"];
      azertyKeys.forEach((key, idx) => {
        const digit = idx + 1;
        const code = `Digit${String(digit)}`;
        expect(
          resolveProgramSwitchKey({
            code,
            key,
            hasVideo: true,
            cameraCount: 9,
          }),
        ).toEqual({
          handled: true,
          intent: { kind: "pin_camera", cameraIndex: idx, digit },
        });
        expect(
          resolveProgramSwitchKey({
            code,
            key,
            altKey: true,
            hasVideo: true,
            cameraCount: 9,
          }),
        ).toEqual({
          handled: true,
          intent: { kind: "preview_camera", cameraIndex: idx, digit },
        });
      });

      expect(
        resolveProgramSwitchKey({
          code: "KeyZ",
          key: "1",
          hasVideo: true,
          cameraCount: 4,
        }),
      ).toEqual({ handled: false, intent: null });
    });

    it("handles out-of-range cameras, W/G/Escape, modifiers, and validation", () => {
      expect(
        resolveProgramSwitchKey({
          code: "Digit4",
          hasVideo: true,
          cameraCount: 2,
        }),
      ).toEqual({
        handled: true,
        intent: {
          kind: "camera_out_of_range",
          cameraIndex: 3,
          digit: 4,
          cameraCount: 2,
        },
      });
      expect(
        resolveProgramSwitchKey({
          code: "KeyW",
          hasVideo: true,
          cameraCount: 2,
        }),
      ).toEqual({ handled: true, intent: { kind: "pin_wide" } });
      expect(
        resolveProgramSwitchKey({
          code: "KeyG",
          hasVideo: true,
          cameraCount: 2,
        }),
      ).toEqual({ handled: true, intent: { kind: "pin_grid" } });
      expect(
        resolveProgramSwitchKey({
          code: "Escape",
          hasVideo: true,
          cameraCount: 2,
          hasActiveLivePin: true,
          hasActivePreview: true,
        }),
      ).toEqual({ handled: true, intent: { kind: "end_live_pin" } });
      expect(
        resolveProgramSwitchKey({
          code: "Escape",
          hasVideo: true,
          cameraCount: 2,
          hasActiveLivePin: false,
          hasActivePreview: true,
        }),
      ).toEqual({ handled: true, intent: { kind: "clear_preview" } });
      expect(
        resolveProgramSwitchKey({
          code: "Escape",
          hasVideo: true,
          cameraCount: 2,
        }),
      ).toEqual({ handled: false, intent: null });

      for (const extra of [
        { code: "Digit1", shiftKey: true },
        { code: "KeyW", altKey: true },
        { code: "KeyG", shiftKey: true },
        { code: "Escape", altKey: true },
        { code: "Digit0" },
        { code: "Space" },
      ]) {
        expect(
          resolveProgramSwitchKey({
            hasVideo: true,
            cameraCount: 4,
            hasActiveLivePin: true,
            ...extra,
          }),
        ).toEqual({ handled: false, intent: null });
      }

      for (const badCount of [-1, 1.5, Number.NaN, Number.POSITIVE_INFINITY]) {
        expect(() =>
          resolveProgramSwitchKey({
            code: "Digit1",
            hasVideo: true,
            cameraCount: badCount,
          }),
        ).toThrow(RangeError);
      }
    });
  });

  describe("applyProgramSwitchIntent and closeLivePinAt", () => {
    it("blocks audio-only transitions and keeps preview/out-of-range non-destructive", () => {
      const audioOnly = createProgramSwitchState({
        hasVideo: false,
        isPlaying: true,
      });
      expect(
        applyProgramSwitchIntent({
          state: audioOnly,
          intent: { kind: "pin_wide" },
          playheadSec: 5,
          program: THREE,
        }),
      ).toEqual({ state: audioOnly, send: null, audio_only_blocked: true });

      const previewed = applyProgramSwitchIntent({
        state: PLAYING,
        intent: { kind: "preview_camera", cameraIndex: 1, digit: 2 },
        playheadSec: 3,
        program: THREE,
      });
      expect(previewed.send).toBeNull();
      expect(previewed.state.previewCameraIndex).toBe(1);
      expect(previewed.state.activeLivePin).toBeNull();

      const cleared = applyProgramSwitchIntent({
        state: previewed.state,
        intent: { kind: "clear_preview" },
        playheadSec: 4,
        program: THREE,
      });
      expect(cleared.send).toBeNull();
      expect(cleared.state.previewCameraIndex).toBeNull();

      const outOfRange = applyProgramSwitchIntent({
        state: previewed.state,
        intent: {
          kind: "camera_out_of_range",
          cameraIndex: 5,
          digit: 6,
          cameraCount: 2,
        },
        playheadSec: 4,
        program: THREE,
      });
      expect(outOfRange).toEqual({
        state: previewed.state,
        send: null,
        audio_only_blocked: false,
      });

      const playCommitted = applyProgramSwitchIntent({
        state: previewed.state,
        intent: digit(0),
        playheadSec: 5,
        program: THREE,
      });
      expect(playCommitted.state.previewCameraIndex).toBeNull();
      expect(playCommitted.state.activeLivePin?.startedAtSec).toBe(5);

      const pausedPreview = { ...previewed.state, isPlaying: false };
      for (const commitIntent of [
        digit(0),
        { kind: "pin_wide" },
        { kind: "pin_grid" },
      ] as const) {
        const pausedCommitted = applyProgramSwitchIntent({
          state: pausedPreview,
          intent: commitIntent,
          playheadSec: 6,
          program: THREE,
        });
        expect(pausedCommitted.state.previewCameraIndex).toBeNull();
        expect(pausedCommitted.send?.kind).toBe("pin");
      }
    });

    it("opens, chains, cycles grid layouts, and closes live pins without zero-duration spam", () => {
      const t1 = applyProgramSwitchIntent({
        state: PLAYING,
        intent: digit(1),
        playheadSec: 10,
        program: THREE,
      });
      expect(t1.send).toBeNull();
      expect(t1.state.activeLivePin).toEqual({
        kind: "camera",
        pick: { cam: "camB", also: [] },
        startedAtSec: 10,
      });

      const t2 = applyProgramSwitchIntent({
        state: t1.state,
        intent: { kind: "pin_wide" },
        playheadSec: 14.5,
        program: THREE,
      });
      expect(t2.send).toEqual({
        kind: "pin",
        payload: { cam: "camB", start: 10, end: 14.5 },
      });
      expect(t2.state.activeLivePin).toEqual({
        kind: "wide",
        pick: { cam: "camA", also: [] },
        startedAtSec: 14.5,
      });

      const tFirst = applyProgramSwitchIntent({
        state: t2.state,
        intent: { kind: "pin_grid" },
        playheadSec: 14.5,
        program: THREE,
      });
      expect(tFirst.send).toBeNull();
      expect(tFirst.state.activeGridLayout).toBe("split_2up");
      expect(tFirst.state.activeLivePin).toEqual({
        kind: "grid",
        pick: { cam: "camA", also: ["camB"] },
        startedAtSec: 14.5,
      });
      const tSame = applyProgramSwitchIntent({
        state: tFirst.state,
        intent: { kind: "pin_grid" },
        playheadSec: 14.5,
        program: THREE,
      });
      expect(tSame.send).toBeNull();
      expect(tSame.state.activeGridLayout).toBe("grid_3up");
      expect(tSame.state.activeLivePin).toEqual({
        kind: "grid",
        pick: { cam: "camA", also: ["camB", "camD"] },
        startedAtSec: 14.5,
      });

      const closed = closeLivePinAt(tSame.state, 22);
      expect(closed.send).toEqual({
        kind: "pin",
        payload: { cam: "camA", start: 14.5, end: 22, also: ["camB", "camD"] },
      });
      expect(closed.state.activeLivePin).toBeNull();

      const zeroClose = closeLivePinAt(tSame.state, 14.5);
      expect(zeroClose.send).toBeNull();
      expect(zeroClose.state.activeLivePin).toBeNull();

      expect(() => closeLivePinAt(tSame.state, 14.4)).toThrow(RangeError);
    });

    it("refuses what the server would reject and never builds a null shot id", () => {
      const press = (
        intent: ProgramSwitchKeyIntent,
        program = THREE,
        playing = true,
        playheadSec = 12,
      ) =>
        applyProgramSwitchIntent({
          state: playing ? PLAYING : PAUSED,
          intent,
          playheadSec,
          program,
        });
      expect(press(digit(2)).send).toEqual({
        kind: "refused",
        reason: "camera_unsynced",
      });
      expect(press(digit(2)).state).toEqual(PLAYING);
      const noWide = programView({ cameras: [programCamera("camA")] });
      expect(press({ kind: "pin_wide" }, noWide).send).toEqual({
        kind: "refused",
        reason: "no_wide_camera",
      });
      const two = programView({
        cameras: [programCamera("camA"), programCamera("camB")],
      });
      const first = applyProgramSwitchIntent({
        state: PLAYING,
        intent: { kind: "pin_grid" },
        playheadSec: 1,
        program: two,
      });
      expect(first.send).toBeNull();
      expect(first.state.activeGridLayout).toBe("split_2up");
      const one = programView({
        cameras: [
          programCamera("camA"),
          programCamera("camB", { synced: false }),
        ],
      });
      const refused = press({ kind: "pin_grid" }, one);
      expect(refused.send).toEqual({
        kind: "refused",
        reason: "too_few_cameras",
      });
      expect(refused.state).toEqual(PLAYING);
    });

    it("pins from the playhead with no end when paused, in a shot or in a gap", () => {
      const res = applyProgramSwitchIntent({
        state: PAUSED,
        intent: digit(1),
        playheadSec: 5,
        program: THREE,
      });
      expect(res.state.activeLivePin).toBeNull();
      expect(res.send).toEqual({
        kind: "pin",
        payload: { cam: "camB", start: 5 },
      });

      const gap = applyProgramSwitchIntent({
        state: PAUSED,
        intent: digit(0),
        playheadSec: 90,
        program: THREE,
      });
      expect(gap.send).toEqual({
        kind: "pin",
        payload: { cam: "camA", start: 90 },
      });

      const grid = applyProgramSwitchIntent({
        state: PAUSED,
        intent: { kind: "pin_grid" },
        playheadSec: 15,
        program: THREE,
      });
      expect(grid.state.activeGridLayout).toBe("split_2up");
      expect(grid.send).toEqual({
        kind: "pin",
        payload: { cam: "camA", start: 15, also: ["camB"] },
      });
    });

    describe("grid cycling and live pin identity", () => {
      const cams = (n: number, unsynced: readonly number[] = []) =>
        programView({
          cameras: Array.from({ length: n }, (_, i) =>
            programCamera(`cam${String(i + 1)}`, {
              synced: !unsynced.includes(i),
            }),
          ),
          shots: [programShot("s1", 0, 100, "cam1")],
        });
      const pressG = (
        state: ReturnType<typeof createProgramSwitchState>,
        program: ReturnType<typeof cams>,
      ) =>
        applyProgramSwitchIntent({
          state,
          intent: { kind: "pin_grid" },
          playheadSec: 1,
          program,
        });
      const cycle = (program: ReturnType<typeof cams>, presses: number) => {
        let state = PAUSED;
        const seen: { layout: string | null; also: readonly string[] }[] = [];
        for (let i = 0; i < presses; i += 1) {
          const out = pressG(state, program);
          state = out.state;
          seen.push({
            layout: state.activeGridLayout,
            also: out.send?.kind === "pin" ? (out.send.payload.also ?? []) : [],
          });
        }
        return seen;
      };

      it("cycles over the sizes the synced cameras support, in camera order", () => {
        expect(cycle(cams(2), 3)).toEqual([
          { layout: "split_2up", also: ["cam2"] },
          { layout: "split_2up", also: ["cam2"] },
          { layout: "split_2up", also: ["cam2"] },
        ]);
        expect(cycle(cams(3), 4).map((g) => g.layout)).toEqual([
          "split_2up",
          "grid_3up",
          "split_2up",
          "grid_3up",
        ]);
        expect(cycle(cams(3), 2)[1]?.also).toEqual(["cam2", "cam3"]);
        expect(cycle(cams(4), 5).map((g) => g.layout)).toEqual([
          "split_2up",
          "grid_3up",
          "grid_4up",
          "split_2up",
          "grid_3up",
        ]);
      });

      it("refuses G with fewer than two synced cameras and leaves the state alone", () => {
        for (const program of [cams(1), cams(3, [1, 2])]) {
          const out = pressG(PAUSED, program);
          expect(out.send).toEqual({
            kind: "refused",
            reason: "too_few_cameras",
          });
          expect(out.state).toEqual(PAUSED);
        }
      });

      it("never sticks when a camera drops out of sync", () => {
        let state = PAUSED;
        for (let i = 0; i < 3; i += 1) state = pressG(state, cams(4)).state;
        expect(state.activeGridLayout).toBe("grid_4up");
        const lost = pressG(state, cams(4, [3]));
        expect(lost.state.activeGridLayout).toBe("split_2up");
        const next = pressG(lost.state, cams(4, [3]));
        expect(next.state.activeGridLayout).toBe("grid_3up");
        expect(pressG(next.state, cams(4, [3])).state.activeGridLayout).toBe(
          "split_2up",
        );
      });

      it("leads the grid with the camera on screen during a live pin", () => {
        const program = cams(3);
        const pinned = applyProgramSwitchIntent({
          state: PLAYING,
          intent: digit(1),
          playheadSec: 2,
          program,
        });
        const out = applyProgramSwitchIntent({
          state: pinned.state,
          intent: { kind: "pin_grid" },
          playheadSec: 5,
          program,
        });
        expect(out.state.activeLivePin?.pick).toEqual({
          cam: "cam2",
          also: ["cam3"],
        });
      });

      it("stores the kind of the key that was pressed", () => {
        const kinds = (
          [digit(0), { kind: "pin_wide" }, { kind: "pin_grid" }] as const
        ).map(
          (intent) =>
            applyProgramSwitchIntent({
              state: PLAYING,
              intent,
              playheadSec: 2,
              program: THREE,
            }).state.activeLivePin?.kind,
        );
        expect(kinds).toEqual(["camera", "wide", "grid"]);
      });
    });

    it("validates bounds, intents and malformed containers", () => {
      const run = (over: Record<string, unknown>) =>
        applyProgramSwitchIntent({
          state: PAUSED,
          intent: { kind: "pin_wide" },
          playheadSec: 2,
          program: THREE,
          ...over,
        });
      expect(() => run({ playheadSec: -1 })).toThrow(RangeError);
      expect(() =>
        run({
          intent: { kind: "toString" } as unknown as ProgramSwitchKeyIntent,
        }),
      ).toThrow(RangeError);
      for (const badInput of [null, []]) {
        expect(() => createProgramSwitchState(badInput as never)).toThrow(
          RangeError,
        );
        expect(() => resolveProgramSwitchKey(badInput as never)).toThrow(
          RangeError,
        );
        expect(() => applyProgramSwitchIntent(badInput as never)).toThrow(
          RangeError,
        );
      }
      expect(() => closeLivePinAt([] as never, 5)).toThrow(RangeError);
      expect(() =>
        closeLivePinAt(
          {
            ...PAUSED,
            activeLivePin: {
              kind: "camera",
              pick: null as never,
              startedAtSec: 1,
            },
          },
          5,
        ),
      ).toThrow(RangeError);
      expect(() =>
        run({
          state: {
            ...PAUSED,
            activeLivePin: {
              kind: "camera",
              pick: { cam: "camA", also: [] },
              startedAtSec: -1,
            },
          },
        }),
      ).toThrow(RangeError);
      expect(() =>
        run({ program: { cameras: { 0: "cam-a" }, shots: [] } }),
      ).toThrow(RangeError);
      for (const badIntent of [
        null,
        [],
        { kind: "pin_camera", cameraIndex: 0, digit: 2 },
        { kind: "preview_camera", cameraIndex: 0, digit: 0 },
        {
          kind: "camera_out_of_range",
          cameraIndex: -1,
          digit: 0,
          cameraCount: 1,
        },
        {
          kind: "camera_out_of_range",
          cameraIndex: 1,
          digit: 2,
          cameraCount: 3,
        },
        {
          kind: "camera_out_of_range",
          cameraIndex: 2,
          digit: 1,
          cameraCount: 1,
        },
      ]) {
        expect(() => run({ intent: badIntent })).toThrow(RangeError);
      }
    });
  });

  describe("director review queue", () => {
    it("filters unreviewed auto switches, formats banners, steps, and marks reviewed", () => {
      const q = buildDirectorReviewQueue(SAMPLE_SHOTS);
      expect(q).toEqual({
        unreviewedCount: 3,
        totalAutoCount: 4,
        bannerLabel: "Director made 3 switches · Review",
        shotIds: ["s3", "s4", "s5"],
        currentIndex: 0,
        currentShotId: "s3",
        canPrev: false,
        canNext: true,
      });

      const next1 = stepDirectorReview(q, "next");
      expect(next1.currentIndex).toBe(1);
      expect(next1.currentShotId).toBe("s4");
      expect(next1.canPrev).toBe(true);
      expect(next1.canNext).toBe(true);

      const clampedEnd = stepDirectorReview(
        stepDirectorReview(next1, "next"),
        "next",
      );
      expect(clampedEnd.currentIndex).toBe(2);
      expect(clampedEnd.currentShotId).toBe("s5");
      expect(clampedEnd.canNext).toBe(false);

      const clampedStart = stepDirectorReview(q, "prev");
      expect(clampedStart.currentIndex).toBe(0);
      expect(clampedStart.canPrev).toBe(false);

      const one = buildDirectorReviewQueue([SAMPLE_SHOTS[2]!]);
      expect(one.bannerLabel).toBe("Director made 1 switch · Review");

      const none = buildDirectorReviewQueue([
        SAMPLE_SHOTS[0]!,
        SAMPLE_SHOTS[1]!,
      ]);
      expect(none).toEqual({
        unreviewedCount: 0,
        totalAutoCount: 1,
        bannerLabel: "All director switches reviewed",
        shotIds: [],
        currentIndex: -1,
        currentShotId: null,
        canPrev: false,
        canNext: false,
      });
      expect(stepDirectorReview(none, "next").currentShotId).toBeNull();

      expect(markShotsReviewed(SAMPLE_SHOTS)).toEqual({});
      expect(markShotsReviewed(SAMPLE_SHOTS, ["s4", "s4", "s3"])).toEqual({
        shot_ids: ["s4", "s3"],
      });
      expect(
        markShotsReviewed([SAMPLE_SHOTS[0]!, SAMPLE_SHOTS[1]!]),
      ).toBeNull();
      expect(markShotsReviewed(SAMPLE_SHOTS, [])).toBeNull();
    });

    it("rejects malformed shots, invalid step direction, and unknown targetShotIds", () => {
      expect(() =>
        buildDirectorReviewQueue([programShot("", 0, 1, "camA")]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([
          programShot("a", 0, 1, "camA"),
          programShot("a", 1, 2, "camA"),
        ]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([programShot("a", 3, 2, "camA")]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([
          programShot("a", 0, 2, "camA", { source: "manual" as "auto" }),
        ]),
      ).toThrow(RangeError);

      const q = buildDirectorReviewQueue(SAMPLE_SHOTS);
      expect(() =>
        stepDirectorReview(q, "toString" as unknown as "next"),
      ).toThrow(RangeError);
      expect(() => markShotsReviewed(SAMPLE_SHOTS, ["missing"])).toThrow(
        RangeError,
      );

      for (const badShots of [null, 42, {}, "s1", [null], [[]]]) {
        expect(() => buildDirectorReviewQueue(badShots as never)).toThrow(
          RangeError,
        );
        expect(() => markShotsReviewed(badShots as never)).toThrow(RangeError);
      }
      for (const badIds of [{}, "s3", 42]) {
        expect(() => markShotsReviewed(SAMPLE_SHOTS, badIds as never)).toThrow(
          RangeError,
        );
      }
      for (const badQueue of [
        null,
        [],
        { ...q, shotIds: {} },
        { ...q, shotIds: [""] },
        { ...q, currentIndex: Number.NaN },
        { ...q, currentIndex: 1.5 },
        { ...q, currentIndex: -1 },
        { ...q, currentIndex: 99 },
        { ...q, shotIds: [], currentIndex: 0 },
      ]) {
        expect(() => stepDirectorReview(badQueue as never, "next")).toThrow(
          RangeError,
        );
      }
    });
  });

  describe("explainShotAngle", () => {
    it("maps video_director.py reason strings and snake_case tokens safely", () => {
      const directorStrings = [
        "primary speaker",
        "cut lead 120ms",
        "seam cover",
        "long shot cutaway",
        "hole hold <= 0.5s",
        "hole fallback",
        "no synced camera media",
      ];
      for (const reason of directorStrings) {
        const exp = explainShotAngle(reason, {
          speakerName: "Ava",
          cameraLabel: "Cam A",
          cutLeadMs: 140,
          lockedBy: "reviewed",
        });
        expect(exp.title.length).toBeGreaterThan(0);
        expect(exp.explanation.length).toBeGreaterThan(0);
        expect(exp.lockBadge).toBe("Reviewed");
      }

      const tokens = [
        "active_speaker",
        "interjection_hold",
        "monologue_cutaway",
        "seam_cover",
        "hole_hold",
        "hole_fallback",
        "no_camera_slate",
        "manual_pin",
        "live_switch",
        "layout_override",
      ];
      for (const token of tokens) {
        const exp = explainShotAngle(token);
        expect(exp.reasonCode).toBe(token);
        expect(exp.lockBadge).toBeNull();
      }

      expect(
        explainShotAngle("cut lead 120ms", {
          speakerName: "Ben",
          cutLeadMs: 120,
        }).explanation,
      ).toContain("120 ms");
      expect(
        explainShotAngle("manual_pin", { cameraLabel: "Wide", lockedBy: "pin" })
          .lockBadge,
      ).toBe("Pinned");
      expect(
        explainShotAngle("seam_cover", { lockedBy: "comment" }).lockBadge,
      ).toBe("Has comment");

      // Object.prototype keys never leak via Map lookup, and "pinned" aliases manual_pin.
      expect(explainShotAngle("pinned")).toEqual({
        reasonCode: "manual_pin",
        title: "Pinned angle",
        explanation: "You pinned this angle here.",
        lockBadge: null,
        detail: "Manual angle choice",
      });
      expect(explainShotAngle("toString").reasonCode).toBe("director_choice");
      expect(explainShotAngle("constructor").reasonCode).toBe(
        "director_choice",
      );
    });

    it("rejects empty reasons, negative/NaN cutLeadMs, and invalid lockedBy", () => {
      for (const bad of ["", "   ", null as unknown as string]) {
        expect(() => explainShotAngle(bad)).toThrow(RangeError);
      }
      expect(() =>
        explainShotAngle("primary speaker", { cutLeadMs: -5 }),
      ).toThrow(RangeError);
      expect(() =>
        explainShotAngle("primary speaker", { cutLeadMs: Number.NaN }),
      ).toThrow(RangeError);
      expect(() =>
        explainShotAngle("primary speaker", {
          lockedBy: "owner" as unknown as "pin",
        }),
      ).toThrow(RangeError);
      for (const badOpts of [null, [], 42]) {
        expect(() =>
          explainShotAngle("primary speaker", badOpts as never),
        ).toThrow(RangeError);
      }
      expect(() =>
        explainShotAngle("primary speaker", { speakerName: 123 as never }),
      ).toThrow(RangeError);
      expect(() =>
        explainShotAngle("primary speaker", { cameraLabel: {} as never }),
      ).toThrow(RangeError);
    });
  });
});
