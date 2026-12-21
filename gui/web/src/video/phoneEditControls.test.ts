import { describe, expect, it } from "vitest";
import { videoCamera } from "../test/videoMonitorFixtures";
import {
  ANGLE_TILE_MIN_HEIGHT_PX,
  ANGLE_TILE_MIN_WIDTH_PX,
  applyCompactReframeAction,
  clampPhoneSheetHeightPx,
  createCompactReframeState,
  HEADER_PINNED_CONTROLS,
  hydrateCompactReframeFromCamera,
  MIN_TAP_TARGET_PX,
  PHONE_MAX_OVERLAY_ROWS,
  PHONE_VIDEO_TOUCH_GESTURES,
  type PhoneAngleCameraInput,
  type PhoneVideoGestureTwin,
  planCompactReframeRow,
  planPhoneAngleSheet,
  resolvePhoneEditorVideoTier,
  verifyPhoneVideoGestureTwins,
} from "./phoneEditControls";

const SAMPLE_CAMERAS: readonly PhoneAngleCameraInput[] = [
  {
    cameraId: "cam-host",
    label: "Host",
    speakerName: "Alex",
    hasFaceThumbnail: true,
    synced: true,
    active: true,
  },
  {
    cameraId: "cam-guest",
    label: "Guest",
    speakerName: "Sam",
    hasFaceThumbnail: true,
    synced: false,
    active: false,
  },
];

const ALL_AVAILABLE_TIERS = {
  proxy360p: true,
  proxy540p: true,
  proxy1080pLocal: true,
  fullResStill: true,
  spriteScrub: true,
} as const;

describe("phoneEditControls", () => {
  describe("canonical constants", () => {
    it("exports #6039 accessibility & layout constants", () => {
      expect(MIN_TAP_TARGET_PX).toBe(44);
      expect(ANGLE_TILE_MIN_WIDTH_PX).toBe(56);
      expect(ANGLE_TILE_MIN_HEIGHT_PX).toBe(44);
      expect(PHONE_MAX_OVERLAY_ROWS).toBe(1);
      expect(HEADER_PINNED_CONTROLS).toEqual(["undo", "redo"]);
    });
  });

  describe("clampPhoneSheetHeightPx", () => {
    it("preserves >= 4 script lines on 390x844 and clamps oversized half sheets", () => {
      const normal = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        sheetDetent: "half",
      });
      expect(normal.visible).toBe(true);
      expect(normal.clamped).toBe(false);
      expect(normal.visibleScriptLines).toBeGreaterThanOrEqual(4);
      expect(normal.meetsScriptFloor).toBe(true);
      expect(normal.headerPinnedControls).toEqual(["undo", "redo"]);

      const oversized = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        requestedMonitorSize: "full",
        textScale: 2.0,
        sheetDetent: "half",
        sheetHalfHeightFraction: 0.78,
      });
      expect(oversized.clamped).toBe(true);
      expect(oversized.monitor.effectiveSize).toBe("mini");
      expect(oversized.sheetHeightPx).toBeLessThan(Math.round(844 * 0.78));
      expect(oversized.visibleScriptLines).toBeGreaterThanOrEqual(4);
      expect(oversized.meetsScriptFloor).toBe(true);

      const biggerFrac = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        requestedMonitorSize: "full",
        textScale: 2.0,
        sheetDetent: "half",
        sheetHalfHeightFraction: 0.85,
      });
      expect(biggerFrac.monitor.effectiveSize).toBe("mini");
      expect(biggerFrac.sheetHeightPx).toBe(oversized.sheetHeightPx);

      const roundedCol = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        sheetDetent: "collapsed",
        sheetCollapsedHeightPx: 60.4,
      });
      expect(roundedCol.sheetHeightPx).toBe(60);
      expect(roundedCol.monitor.availableScriptHeightPx).toBe(
        844 - 48 - 64 - 60 - 88,
      );
    });

    it("preserves >= 2 script lines and mini monitor on 320x568 and landscape viewports", () => {
      const compact = clampPhoneSheetHeightPx({
        viewportWidth: 320,
        viewportHeight: 568,
        hasVideo: true,
        textScale: 2.0,
        sheetDetent: "half",
        sheetHalfHeightFraction: 0.5,
      });
      expect(compact.clamped).toBe(true);
      expect(compact.monitor.effectiveSize).toBe("mini");
      expect(compact.visibleScriptLines).toBeGreaterThanOrEqual(2);
      expect(compact.meetsScriptFloor).toBe(true);

      const landscape844 = clampPhoneSheetHeightPx({
        viewportWidth: 844,
        viewportHeight: 390,
        hasVideo: true,
        sheetDetent: "half",
        sheetHalfHeightFraction: 0.42,
      });
      expect(landscape844.clamped).toBe(true);
      expect(landscape844.monitor.effectiveSize).toBe("mini");
      expect(landscape844.visibleScriptLines).toBeGreaterThanOrEqual(2);
      expect(landscape844.meetsScriptFloor).toBe(true);

      const landscape667 = clampPhoneSheetHeightPx({
        viewportWidth: 667,
        viewportHeight: 375,
        hasVideo: true,
        sheetDetent: "half",
        sheetHalfHeightFraction: 0.42,
      });
      expect(landscape667.clamped).toBe(true);
      expect(landscape667.monitor.effectiveSize).toBe("mini");
      expect(landscape667.visibleScriptLines).toBeGreaterThanOrEqual(2);
      expect(landscape667.meetsScriptFloor).toBe(true);
    });

    it("handles collapsed and expanded detents and zero collapsed height", () => {
      const collapsed = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        sheetDetent: "collapsed",
        sheetCollapsedHeightPx: 56,
      });
      expect(collapsed.sheetHeightPx).toBe(56);
      expect(collapsed.clamped).toBe(false);

      const expanded = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: true,
        sheetDetent: "expanded",
        headerHeightPx: 48,
      });
      expect(expanded.sheetHeightPx).toBe(844 - 48);
      expect(expanded.clamped).toBe(false);

      const zeroCollapsedClamp = clampPhoneSheetHeightPx({
        viewportWidth: 844,
        viewportHeight: 280,
        hasVideo: true,
        textScale: 2.0,
        sheetDetent: "half",
        sheetCollapsedHeightPx: 0,
        sheetHalfHeightFraction: 0.8,
      });
      expect(zeroCollapsedClamp.clamped).toBe(true);
      expect(zeroCollapsedClamp.sheetHeightPx).toBeGreaterThanOrEqual(0);
    });

    it("hides sheet on audio-only projects while preserving pinned header undo/redo", () => {
      const audioOnly = clampPhoneSheetHeightPx({
        viewportWidth: 390,
        viewportHeight: 844,
        hasVideo: false,
        requestedMonitorSize: "full",
      });
      expect(audioOnly.visible).toBe(false);
      expect(audioOnly.sheetHeightPx).toBe(0);
      expect(audioOnly.monitor.effectiveSize).toBe("off");
      expect(audioOnly.headerPinnedControls).toEqual(["undo", "redo"]);
      expect(audioOnly.clamped).toBe(false);
    });
  });

  describe("planPhoneAngleSheet", () => {
    it("builds >= 56x44 camera & layout tiles and disables unsynced cameras", () => {
      const plan = planPhoneAngleSheet({
        viewportWidth: 390,
        viewportHeight: 844,
        cameras: SAMPLE_CAMERAS,
        hasVideo: true,
      });
      expect(plan.visible).toBe(true);
      expect(plan.overlayRowCount).toBe(1);
      expect(plan.headerPinnedControls).toEqual(["undo", "redo"]);
      expect(plan.meetsAllTapFloors).toBe(true);
      expect(plan.tiles.map((t) => t.label)).toEqual([
        "Host",
        "Guest",
        "Wide",
        "Grid",
      ]);

      const hostTile = plan.tiles[0];
      const guestTile = plan.tiles[1];
      const wideTile = plan.tiles[2];
      const gridTile = plan.tiles[3];
      expect(hostTile?.active).toBe(true);
      expect(hostTile?.disabled).toBe(false);
      expect(hostTile?.hasFaceThumbnail).toBe(true);
      expect(guestTile?.synced).toBe(false);
      expect(guestTile?.disabled).toBe(true);
      expect(wideTile?.layout).toBe("wide");
      expect(gridTile?.layout).toBe("grid");

      for (const tile of plan.tiles) {
        expect(tile.tileWidthPx).toBeGreaterThanOrEqual(56);
        expect(tile.tileHeightPx).toBeGreaterThanOrEqual(44);
        expect(tile.overlayRowCount).toBe(1);
        expect(tile.ariaLabel.length).toBeGreaterThan(0);
      }
    });

    it("prefers wider readable columns at 200% text scale or <= 360px width", () => {
      const fourCams: readonly PhoneAngleCameraInput[] = [
        ...SAMPLE_CAMERAS,
        {
          cameraId: "cam-3",
          label: "Desk",
          hasFaceThumbnail: false,
          synced: true,
          active: false,
        },
        {
          cameraId: "cam-4",
          label: "Overhead",
          hasFaceThumbnail: false,
          synced: true,
          active: false,
        },
      ];
      const normal = planPhoneAngleSheet({
        viewportWidth: 390,
        viewportHeight: 844,
        cameras: fourCams,
        hasVideo: true,
        textScale: 1.0,
      });
      const largeText = planPhoneAngleSheet({
        viewportWidth: 390,
        viewportHeight: 844,
        cameras: fourCams,
        hasVideo: true,
        textScale: 2.0,
      });
      const narrow = planPhoneAngleSheet({
        viewportWidth: 320,
        viewportHeight: 568,
        cameras: fourCams,
        hasVideo: true,
        textScale: 1.0,
      });
      expect(largeText.columns).toBeLessThan(normal.columns);
      expect(narrow.columns).toBeLessThan(normal.columns);
      expect(largeText.meetsAllTapFloors).toBe(true);
      expect(narrow.meetsAllTapFloors).toBe(true);
    });

    it("supports includeLayoutTiles: false, empty cameras, and audio-only hiding", () => {
      const noLayout = planPhoneAngleSheet({
        viewportWidth: 390,
        viewportHeight: 844,
        cameras: [],
        hasVideo: true,
        includeLayoutTiles: false,
      });
      expect(noLayout.visible).toBe(true);
      expect(noLayout.tiles).toEqual([]);
      expect(noLayout.columns).toBe(0);

      const audioOnly = planPhoneAngleSheet({
        viewportWidth: 390,
        viewportHeight: 844,
        cameras: SAMPLE_CAMERAS,
        hasVideo: false,
      });
      expect(audioOnly.visible).toBe(false);
      expect(audioOnly.tiles).toEqual([]);
      expect(audioOnly.columns).toBe(0);
      expect(audioOnly.overlayRowCount).toBe(0);
      expect(audioOnly.headerPinnedControls).toEqual(["undo", "redo"]);
    });
  });

  describe("compact reframe row controller", () => {
    it("applies actions, clamps zoom in [1,4] & focal in [0,1], and resets", () => {
      let state = createCompactReframeState();
      expect(state).toEqual({
        aspectRatio: "16:9",
        focalX: 0.5,
        focalY: 0.5,
        zoom: 1.0,
        autoFramed: false,
        isDirty: false,
      });

      state = applyCompactReframeAction(state, {
        type: "set_aspect",
        aspectRatio: "9:16",
      });
      expect(state.aspectRatio).toBe("9:16");
      expect(state.isDirty).toBe(true);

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

    it("plans >= 44x44 single-row buttons and hides on audio-only", () => {
      const initial = createCompactReframeState();
      const row = planCompactReframeRow({
        state: initial,
        hasVideo: true,
        viewportWidth: 390,
      });
      expect(row.visible).toBe(true);
      expect(row.overlayRowCount).toBe(1);
      expect(row.headerPinnedControls).toEqual(["undo", "redo"]);
      expect(row.meetsAllTapFloors).toBe(true);

      for (const btn of row.buttons) {
        expect(btn.hitWidthPx).toBeGreaterThanOrEqual(44);
        expect(btn.hitHeightPx).toBeGreaterThanOrEqual(44);
      }
      expect(row.buttons.find((b) => b.id === "zoom_out")?.disabled).toBe(true);
      expect(row.buttons.find((b) => b.id === "reset")?.disabled).toBe(true);
      expect(row.buttons.find((b) => b.id === "aspect:16:9")?.active).toBe(
        true,
      );

      const audioOnly = planCompactReframeRow({
        state: initial,
        hasVideo: false,
      });
      expect(audioOnly.visible).toBe(false);
      expect(audioOnly.buttons).toEqual([]);
      expect(audioOnly.overlayRowCount).toBe(0);
      expect(audioOnly.headerPinnedControls).toEqual(["undo", "redo"]);
    });
  });

  describe("touch gesture twin registry", () => {
    it("verifies all 5 default phone video gestures pass the 44px twin audit", () => {
      expect(PHONE_VIDEO_TOUCH_GESTURES).toHaveLength(5);
      const audit = verifyPhoneVideoGestureTwins();
      expect(audit).toEqual({
        valid: true,
        totalGestures: 5,
        missingTwinIds: [],
        subFloorTargetIds: [],
      });
      const pin = PHONE_VIDEO_TOUCH_GESTURES.find(
        (g) => g.gestureId === "long_press_shot_pin",
      );
      expect(pin?.minHitWidthPx).toBe(56);
    });

    it("flags missing visible twin labels/IDs and sub-44px hit targets", () => {
      const broken: readonly PhoneVideoGestureTwin[] = [
        {
          gestureId: "pinch_reframe_zoom",
          touchHint: "Pinch preview",
          visibleTwinButtonId: "",
          visibleTwinLabel: "Zoom",
          minHitWidthPx: 44,
          minHitHeightPx: 44,
          keyboardTwin: "+ / -",
        },
        {
          gestureId: "drag_reframe_pan",
          touchHint: "Drag preview",
          visibleTwinButtonId: "pan_nudge",
          visibleTwinLabel: "Pan",
          minHitWidthPx: 40,
          minHitHeightPx: 44,
          keyboardTwin: "Arrow keys",
        },
      ];
      const audit = verifyPhoneVideoGestureTwins(broken);
      expect(audit.valid).toBe(false);
      expect(audit.totalGestures).toBe(2);
      expect(audit.missingTwinIds).toEqual(["pinch_reframe_zoom"]);
      expect(audit.subFloorTargetIds).toEqual(["drag_reframe_pan"]);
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
      expect(dirtyRow.buttons.find((b) => b.id === "reset")?.disabled).toBe(
        false,
      );

      const hugeGrid = planPhoneAngleSheet({
        viewportWidth: 1e308,
        viewportHeight: 844,
        tileGapPx: 1e308,
        cameras: SAMPLE_CAMERAS,
        hasVideo: true,
      });
      expect(hugeGrid.columns).toBe(2);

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
      expect(() => clampPhoneSheetHeightPx(bad(null))).toThrow(RangeError);
      expect(() => clampPhoneSheetHeightPx(bad([]))).toThrow(RangeError);
      expect(() =>
        clampPhoneSheetHeightPx({
          viewportWidth: -1,
          viewportHeight: 844,
          hasVideo: true,
        }),
      ).toThrow(RangeError);
      expect(() =>
        clampPhoneSheetHeightPx({
          viewportWidth: 390,
          viewportHeight: Number.NaN,
          hasVideo: true,
        }),
      ).toThrow(RangeError);
      expect(() =>
        clampPhoneSheetHeightPx({
          viewportWidth: 390,
          viewportHeight: Number.POSITIVE_INFINITY,
          hasVideo: true,
        }),
      ).toThrow(RangeError);
      expect(() =>
        clampPhoneSheetHeightPx({
          viewportWidth: 390,
          viewportHeight: 844,
          hasVideo: bad("yes"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        clampPhoneSheetHeightPx({
          viewportWidth: 390,
          viewportHeight: 844,
          hasVideo: true,
          sheetDetent: bad("quarter"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        planPhoneAngleSheet({
          viewportWidth: 390,
          viewportHeight: 844,
          cameras: bad("not-array"),
          hasVideo: true,
        }),
      ).toThrow(RangeError);
      expect(() =>
        planPhoneAngleSheet({
          viewportWidth: 390,
          viewportHeight: 844,
          cameras: [
            bad({
              cameraId: "",
              label: "A",
              hasFaceThumbnail: true,
              synced: true,
              active: false,
            }),
          ],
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
      expect(() => verifyPhoneVideoGestureTwins(bad({}))).toThrow(RangeError);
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

    it("rejects Object.prototype keys in enums, IDs, and object payloads", () => {
      for (const protoKey of [
        "__proto__",
        "constructor",
        "toString",
        "hasOwnProperty",
      ]) {
        expect(() =>
          createCompactReframeState({ aspectRatio: bad(protoKey) }),
        ).toThrow(RangeError);
        expect(() =>
          planPhoneAngleSheet({
            viewportWidth: 390,
            viewportHeight: 844,
            cameras: [
              {
                cameraId: protoKey,
                label: "Host",
                hasFaceThumbnail: true,
                synced: true,
                active: false,
              },
            ],
            hasVideo: true,
          }),
        ).toThrow(RangeError);
        expect(() =>
          verifyPhoneVideoGestureTwins([
            {
              gestureId: protoKey,
              touchHint: "Tap",
              visibleTwinButtonId: "btn",
              visibleTwinLabel: "Btn",
              minHitWidthPx: 44,
              minHitHeightPx: 44,
              keyboardTwin: "K",
            },
          ]),
        ).toThrow(RangeError);
        expect(() =>
          clampPhoneSheetHeightPx(
            bad({
              viewportWidth: 390,
              viewportHeight: 844,
              hasVideo: true,
              [protoKey]: 1,
            }),
          ),
        ).toThrow(RangeError);
      }
    });

    it("hydrates compact reframe state safely from camera.framing_default", () => {
      expect(hydrateCompactReframeFromCamera(null)).toEqual(
        createCompactReframeState(),
      );
      expect(hydrateCompactReframeFromCamera(videoCamera())).toEqual(
        createCompactReframeState(),
      );
      expect(
        hydrateCompactReframeFromCamera(
          videoCamera({
            framing_default: { aspect: "9:16", cx: 0.35, cy: 0.45, zoom: 1.5 },
          }),
        ),
      ).toEqual({
        aspectRatio: "9:16",
        focalX: 0.35,
        focalY: 0.45,
        zoom: 1.5,
        autoFramed: false,
        isDirty: true,
      });
      expect(
        hydrateCompactReframeFromCamera(
          videoCamera({
            framing_default: {
              aspect: "1:1",
              cx: Number.NaN,
              cy: 1.6,
              zoom: 9,
            },
          }),
        ),
      ).toEqual({
        aspectRatio: "1:1",
        focalX: 0.5,
        focalY: 1,
        zoom: 4,
        autoFramed: false,
        isDirty: true,
      });
    });
  });
});
