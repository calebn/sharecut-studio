import { describe, expect, it } from "vitest";
import {
  applyCompactReframeAction,
  createCompactReframeState,
  planCompactReframeRow,
  resolvePhoneEditorVideoTier,
} from "./phoneEditControls";

const ALL_AVAILABLE_TIERS = {
  proxy360p: true,
  proxy540p: true,
  proxy1080pLocal: true,
  fullResStill: true,
  spriteScrub: true,
} as const;

describe("phoneEditControls", () => {
  describe("compact reframe row controller", () => {
    it("applies actions, clamps zoom in [1,4] & focal in [0,1], and resets", () => {
      let state = createCompactReframeState();
      expect(state).toEqual({
        aspectRatio: "16:9",
        focalX: 0.5,
        focalY: 0.5,
        zoom: 1.0,
        whole: false,
        autoFramed: false,
        isDirty: false,
      });

      state = applyCompactReframeAction(state, { type: "zoom_in", step: 5 });
      expect(state.zoom).toBe(4.0);
      state = applyCompactReframeAction(state, { type: "zoom_out", step: 10 });
      expect(state.zoom).toBe(1.0);
      state = applyCompactReframeAction(state, {
        type: "step_zoom",
        delta: 0.5,
      });
      expect(state.zoom).toBe(1.5);

      state = applyCompactReframeAction(state, {
        type: "nudge_pan",
        direction: "left",
        step: 2,
      });
      expect(state.focalX).toBe(0);
      state = applyCompactReframeAction(state, {
        type: "nudge_pan",
        direction: "right",
        step: 2,
      });
      expect(state.focalX).toBe(1);
      state = applyCompactReframeAction(state, {
        type: "nudge_pan",
        direction: "up",
        step: 2,
      });
      expect(state.focalY).toBe(0);
      state = applyCompactReframeAction(state, {
        type: "nudge_pan",
        direction: "down",
        step: 2,
      });
      expect(state.focalY).toBe(1);

      state = applyCompactReframeAction(state, {
        type: "auto_frame_face",
        focalX: 0.45,
        focalY: 0.35,
        zoom: 1.4,
      });
      expect(state.autoFramed).toBe(true);
      expect(state.isDirty).toBe(true);

      state = applyCompactReframeAction(state, { type: "reset" });
      expect(state).toEqual(createCompactReframeState());
    });

    it("shows all of the picture and goes back to the crop there was", () => {
      const zoomed = createCompactReframeState({ zoom: 2, focalX: 0.3 });
      const whole = applyCompactReframeAction(zoomed, { type: "toggle_whole" });
      expect(whole).toMatchObject({ whole: true, zoom: 2, focalX: 0.3 });
      const row = planCompactReframeRow({ state: whole, hasVideo: true });
      expect(row.find((b) => b.id === "whole")).toMatchObject({
        label: "Show all of it",
        active: true,
        disabled: false,
      });
      const off = row.filter((b) => b.disabled).map((b) => b.id);
      expect(off).toEqual([
        "zoom_out",
        "zoom_in",
        "pan_left",
        "pan_right",
        "pan_up",
        "pan_down",
        "auto_frame",
      ]);
      expect(
        applyCompactReframeAction(whole, { type: "toggle_whole" }),
      ).toEqual(zoomed);
    });

    it("plans the buttons, and none without video", () => {
      const initial = createCompactReframeState();
      const row = planCompactReframeRow({
        state: initial,
        hasVideo: true,
      });
      expect(row.find((b) => b.id === "zoom_out")?.disabled).toBe(true);
      expect(row.find((b) => b.id === "reset")?.disabled).toBe(true);
      expect(row.find((b) => b.id === "aspect:16:9")?.active).toBe(true);

      expect(
        planCompactReframeRow({ state: initial, hasVideo: false }),
      ).toEqual([]);
    });
  });

  describe("resolvePhoneEditorVideoTier", () => {
    it("selects proxy_360p on playback and blocks proxy_1080p_local on share links", () => {
      const playing = resolvePhoneEditorVideoTier({
        mode: "playing",
        hasCameraMedia: true,
        availableTiers: ALL_AVAILABLE_TIERS,
      });
      expect(playing.tier).toBe("proxy_360p");
      expect(playing.decodesOriginal4K).toBe(false);
      expect(playing.localOnlyAllowed).toBe(false);

      const only540 = resolvePhoneEditorVideoTier({
        mode: "playing",
        hasCameraMedia: true,
        online: true,
        availableTiers: {
          proxy360p: false,
          proxy540p: true,
          proxy1080pLocal: true,
          fullResStill: false,
          spriteScrub: false,
        },
      });
      expect(only540.tier).toBe("no_camera_slate");
      expect(only540.localOnlyAllowed).toBe(false);

      const preDirty = createCompactReframeState({
        zoom: 2.5,
        aspectRatio: "9:16",
        focalX: 0.2,
      });
      expect(preDirty.isDirty).toBe(true);
      const dirtyRow = planCompactReframeRow({
        state: preDirty,
        hasVideo: true,
      });
      expect(dirtyRow.find((b) => b.id === "reset")?.disabled).toBe(false);

      const paused = resolvePhoneEditorVideoTier({
        mode: "paused",
        hasCameraMedia: true,
        availableTiers: ALL_AVAILABLE_TIERS,
      });
      expect(paused.tier).toBe("full_res_still");

      const scrubbing = resolvePhoneEditorVideoTier({
        mode: "scrubbing",
        hasCameraMedia: true,
        availableTiers: ALL_AVAILABLE_TIERS,
      });
      expect(scrubbing.tier).toBe("sprite_scrub");
    });
  });

  describe("RangeError strict runtime validation", () => {
    function bad<T>(v: unknown): T {
      return v as T;
    }

    it("rejects invalid numbers, booleans, enums, non-objects, non-arrays, and contradictory isDirty", () => {
      expect(() =>
        createCompactReframeState({ zoom: 2.5, isDirty: false }),
      ).toThrow(RangeError);
      expect(() => createCompactReframeState({ isDirty: true })).toThrow(
        RangeError,
      );
      expect(() =>
        planCompactReframeRow({
          state: { ...createCompactReframeState(), isDirty: true },
          hasVideo: true,
        }),
      ).toThrow(RangeError);
      expect(() => createCompactReframeState({ zoom: 5 })).toThrow(RangeError);
      expect(() => createCompactReframeState({ focalX: -0.1 })).toThrow(
        RangeError,
      );
      expect(() =>
        applyCompactReframeAction(
          createCompactReframeState(),
          bad({ type: "nope" }),
        ),
      ).toThrow(RangeError);
      expect(() =>
        applyCompactReframeAction(createCompactReframeState(), {
          type: "nudge_pan",
          direction: bad("diagonal"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        resolvePhoneEditorVideoTier({
          mode: bad("fast"),
          hasCameraMedia: true,
          availableTiers: ALL_AVAILABLE_TIERS,
        }),
      ).toThrow(RangeError);
      expect(() =>
        resolvePhoneEditorVideoTier({
          mode: "playing",
          hasCameraMedia: true,
          availableTiers: bad({ ...ALL_AVAILABLE_TIERS, proxy360p: "yes" }),
        }),
      ).toThrow(RangeError);
    });

    it("rejects Object.prototype keys in enums", () => {
      for (const protoKey of [
        "__proto__",
        "constructor",
        "toString",
        "hasOwnProperty",
      ]) {
        expect(() =>
          createCompactReframeState({ aspectRatio: bad(protoKey) }),
        ).toThrow(RangeError);
      }
    });
  });
});
