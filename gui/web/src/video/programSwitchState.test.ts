import { describe, expect, it } from "vitest";
import {
  applyProgramSwitchIntent,
  buildDirectorReviewQueue,
  closeLivePinAt,
  createProgramSwitchState,
  type DirectorReviewShotInput,
  explainShotAngle,
  markShotsReviewed,
  PROGRAM_GRID_CYCLE,
  type ProgramSwitchKeyIntent,
  resolveProgramSwitchKey,
  stepDirectorReview,
} from "./programSwitchState";

const SAMPLE_SHOTS: readonly DirectorReviewShotInput[] = [
  {
    id: "s1",
    startSec: 0,
    endSec: 4,
    origin: "pinned",
    kind: "camera",
    reviewed: false,
  },
  {
    id: "s2",
    startSec: 4,
    endSec: 9,
    origin: "auto",
    kind: "camera",
    reviewed: true,
  },
  {
    id: "s3",
    startSec: 9,
    endSec: 15,
    origin: "auto",
    kind: "camera",
    reviewed: false,
  },
  {
    id: "s4",
    startSec: 15,
    endSec: 15.4,
    origin: "auto",
    kind: "hold",
    reviewed: false,
  },
  { id: "s5", startSec: 15.4, endSec: 20, origin: "auto", kind: "no_camera" },
];

describe("programSwitchState", () => {
  describe("createProgramSwitchState", () => {
    it("initializes defaults and validates inputs", () => {
      expect(PROGRAM_GRID_CYCLE).toEqual(["split_2up", "grid_3up", "grid_4up"]);
      expect(createProgramSwitchState({ hasVideo: true })).toEqual({
        hasVideo: true,
        isPlaying: false,
        activeLivePin: null,
        previewCameraIndex: null,
        activeGridLayout: "split_2up",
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
        }),
      ).toEqual({ state: audioOnly, command: null, audio_only_blocked: true });

      const base = createProgramSwitchState({
        hasVideo: true,
        isPlaying: true,
      });
      const previewed = applyProgramSwitchIntent({
        state: base,
        intent: { kind: "preview_camera", cameraIndex: 1, digit: 2 },
        playheadSec: 3,
      });
      expect(previewed.command).toBeNull();
      expect(previewed.state.previewCameraIndex).toBe(1);
      expect(previewed.state.activeLivePin).toBeNull();

      const cleared = applyProgramSwitchIntent({
        state: previewed.state,
        intent: { kind: "clear_preview" },
        playheadSec: 4,
      });
      expect(cleared.command).toBeNull();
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
      });
      expect(outOfRange).toEqual({
        state: previewed.state,
        command: null,
        audio_only_blocked: false,
      });

      // Committing pin_camera / pin_wide / pin_grid (playing or paused) clears previewCameraIndex.
      const playCommitted = applyProgramSwitchIntent({
        state: previewed.state,
        intent: { kind: "pin_camera", cameraIndex: 0, digit: 1 },
        playheadSec: 5,
      });
      expect(playCommitted.state.previewCameraIndex).toBeNull();
      expect(playCommitted.state.activeLivePin?.startedAtSec).toBe(5);

      const pausedPreview = { ...previewed.state, isPlaying: false };
      for (const commitIntent of [
        { kind: "pin_camera", cameraIndex: 0, digit: 1 },
        { kind: "pin_wide" },
        { kind: "pin_grid" },
      ] as const) {
        const pausedCommitted = applyProgramSwitchIntent({
          state: pausedPreview,
          intent: commitIntent,
          playheadSec: 6,
          activeShotId: "s1",
        });
        expect(pausedCommitted.state.previewCameraIndex).toBeNull();
        expect(pausedCommitted.command?.type).toBe("SetShotAngle");
      }
    });

    it("opens, chains, cycles grid layouts, and closes live pins without zero-duration spam", () => {
      const cameras = [{ cameraId: "cam-a" }, { id: "cam-b" }];
      let state = createProgramSwitchState({ hasVideo: true, isPlaying: true });

      const t1 = applyProgramSwitchIntent({
        state,
        intent: { kind: "pin_camera", cameraIndex: 0, digit: 1 },
        playheadSec: 10,
        cameras,
      });
      expect(t1.command).toBeNull();
      expect(t1.state.activeLivePin).toEqual({
        target: { kind: "camera", cameraIndex: 0, cameraId: "cam-a" },
        startedAtSec: 10,
      });
      state = t1.state;

      const t2 = applyProgramSwitchIntent({
        state,
        intent: { kind: "pin_wide" },
        playheadSec: 14.5,
      });
      expect(t2.command).toEqual({
        type: "PinShot",
        target: { kind: "camera", cameraIndex: 0, cameraId: "cam-a" },
        startSec: 10,
        endSec: 14.5,
      });
      expect(t2.state.activeLivePin).toEqual({
        target: { kind: "wide" },
        startedAtSec: 14.5,
      });
      state = t2.state;

      // Same timestamp should replace activeLivePin without zero-duration PinShot spam.
      const tSame = applyProgramSwitchIntent({
        state,
        intent: { kind: "pin_grid" },
        playheadSec: 14.5,
      });
      expect(tSame.command).toBeNull();
      expect(tSame.state.activeGridLayout).toBe("grid_3up");
      expect(tSame.state.activeLivePin).toEqual({
        target: { kind: "grid", layout: "grid_3up" },
        startedAtSec: 14.5,
      });
      state = tSame.state;

      const t3 = applyProgramSwitchIntent({
        state,
        intent: { kind: "pin_grid" },
        playheadSec: 18,
      });
      expect(t3.command).toEqual({
        type: "PinShot",
        target: { kind: "grid", layout: "grid_3up" },
        startSec: 14.5,
        endSec: 18,
      });
      expect(t3.state.activeGridLayout).toBe("grid_4up");
      state = t3.state;

      const closed = closeLivePinAt(state, 22);
      expect(closed.command).toEqual({
        type: "PinShot",
        target: { kind: "grid", layout: "grid_4up" },
        startSec: 18,
        endSec: 22,
      });
      expect(closed.state.activeLivePin).toBeNull();

      const zeroClose = closeLivePinAt(state, 18);
      expect(zeroClose.command).toBeNull();
      expect(zeroClose.state.activeLivePin).toBeNull();

      expect(() => closeLivePinAt(state, 17.9)).toThrow(RangeError);
    });

    it("emits SetShotAngle when paused and validates bounds/intents", () => {
      const paused = createProgramSwitchState({
        hasVideo: true,
        isPlaying: false,
      });
      const res = applyProgramSwitchIntent({
        state: paused,
        intent: { kind: "pin_camera", cameraIndex: 1, digit: 2 },
        playheadSec: 7.25,
        cameras: ["cam-1", "cam-2"],
        activeShotId: "shot-0002",
      });
      expect(res.state.activeLivePin).toBeNull();
      expect(res.command).toEqual({
        type: "SetShotAngle",
        shotId: "shot-0002",
        target: { kind: "camera", cameraIndex: 1, cameraId: "cam-2" },
        atSec: 7.25,
      });

      const gridPaused = applyProgramSwitchIntent({
        state: paused,
        intent: { kind: "pin_grid" },
        playheadSec: 8,
      });
      expect(gridPaused.state.activeGridLayout).toBe("grid_3up");
      expect(gridPaused.command).toEqual({
        type: "SetShotAngle",
        shotId: null,
        target: { kind: "grid", layout: "grid_3up" },
        atSec: 8,
      });

      expect(() =>
        applyProgramSwitchIntent({
          state: paused,
          intent: { kind: "pin_wide" },
          playheadSec: -1,
        }),
      ).toThrow(RangeError);
      expect(() =>
        applyProgramSwitchIntent({
          state: paused,
          intent: { kind: "toString" } as unknown as ProgramSwitchKeyIntent,
          playheadSec: 0,
        }),
      ).toThrow(RangeError);

      // Strict RangeError validation on malformed containers & indices.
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
            ...paused,
            activeLivePin: { target: null as never, startedAtSec: 1 },
          },
          5,
        ),
      ).toThrow(RangeError);
      expect(() =>
        applyProgramSwitchIntent({
          state: {
            ...paused,
            activeLivePin: { target: { kind: "wide" }, startedAtSec: -1 },
          },
          intent: { kind: "pin_wide" },
          playheadSec: 2,
        }),
      ).toThrow(RangeError);
      expect(() =>
        applyProgramSwitchIntent({
          state: paused,
          intent: { kind: "pin_camera", cameraIndex: 0, digit: 1 },
          playheadSec: 2,
          cameras: { 0: "cam-a" } as never,
        }),
      ).toThrow(RangeError);
      expect(() =>
        applyProgramSwitchIntent({
          state: paused,
          intent: { kind: "pin_wide" },
          playheadSec: 2,
          activeShotId: 123 as never,
        }),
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
        expect(() =>
          applyProgramSwitchIntent({
            state: paused,
            intent: badIntent as never,
            playheadSec: 2,
          }),
        ).toThrow(RangeError);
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

      expect(markShotsReviewed(SAMPLE_SHOTS)).toEqual({
        type: "MarkShotsReviewed",
        shotIds: ["s3", "s4", "s5"],
      });
      expect(markShotsReviewed(SAMPLE_SHOTS, ["s4", "s4", "s3"])).toEqual({
        type: "MarkShotsReviewed",
        shotIds: ["s4", "s3"],
      });
    });

    it("rejects malformed shots, invalid step direction, and unknown targetShotIds", () => {
      expect(() =>
        buildDirectorReviewQueue([
          { id: "", startSec: 0, endSec: 1, origin: "auto", kind: "camera" },
        ]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([
          { id: "a", startSec: 0, endSec: 1, origin: "auto", kind: "camera" },
          { id: "a", startSec: 1, endSec: 2, origin: "auto", kind: "camera" },
        ]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([
          { id: "a", startSec: 3, endSec: 2, origin: "auto", kind: "camera" },
        ]),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectorReviewQueue([
          {
            id: "a",
            startSec: 0,
            endSec: 2,
            origin: "manual" as "auto",
            kind: "camera",
          },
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
