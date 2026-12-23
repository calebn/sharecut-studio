import { describe, expect, it } from "vitest";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramCameraView } from "../types/project.generated";
import {
  createProgramSwitchState,
  type ProgramSwitchState,
} from "./programSwitchState";
import {
  buildAngleStripItems,
  buildDirectTheShowCard,
  buildProgramToolbarState,
  buildShotInspectorModel,
  PROGRAM_MODES,
  type ProgramLayout,
  type ProgramMode,
  type ShotInspectorExtras,
} from "./videoProgramViewModel";

function makeCameras(
  count: number,
  unsyncedIndices: number[] = [],
): ProgramCameraView[] {
  const unsynced = new Set(unsyncedIndices);
  return Array.from({ length: count }, (_, idx) =>
    programCamera(`cam-${String(idx + 1)}`, {
      label: `Camera ${String(idx + 1)}`,
      synced: !unsynced.has(idx),
      wide: idx === 0,
    }),
  );
}

const SAMPLE_SHOTS = [
  programShot("s1", 0, 5, "cam-1", { source: "pinned" }),
  programShot("s2", 5, 12, "cam-1", { reviewed: true }),
  programShot("s3", 12, 18, "cam-2"),
  programShot("s4", 18, 22, "cam-1"),
];

const program = (
  cameras: ProgramCameraView[],
  over: Partial<Parameters<typeof programView>[0]> = {},
) => programView({ cameras, ...over });
const live = (
  cam: string,
  also: string[] = [],
  kind: "camera" | "wide" | "grid" = also.length > 0 ? "grid" : "camera",
): ProgramSwitchState => ({
  ...createProgramSwitchState({ hasVideo: true }),
  activeLivePin: { kind, pick: { cam, also }, startedAtSec: 3 },
});

describe("videoProgramViewModel", () => {
  describe("audio-only sovereignty", () => {
    it("hides all 4 view models when hasVideo is false or cameras are empty", () => {
      const switchState = createProgramSwitchState({ hasVideo: false });
      for (const scenario of [
        { hasVideo: false, cameras: makeCameras(2) },
        { hasVideo: true, cameras: [] as ProgramCameraView[] },
      ]) {
        const card = buildDirectTheShowCard({
          hasVideo: scenario.hasVideo,
          program: program(scenario.cameras),
          cardDismissed: false,
        });
        expect(card.visible).toBe(false);
        expect(card.hiddenReason).toBe(
          scenario.hasVideo ? "no_cameras" : "audio_only",
        );
        expect(buildAngleStripItems({ ...scenario, switchState })).toEqual({
          visible: false,
          items: [],
          syncedCount: 0,
          unsyncedCount: 0,
        });
        expect(
          buildProgramToolbarState({
            hasVideo: scenario.hasVideo,
            program: program(scenario.cameras, {
              mode: "auto",
              shots: SAMPLE_SHOTS,
            }),
            switchState,
          }),
        ).toEqual({
          visible: false,
          programMode: "auto",
          modeOptions: [],
          reviewQueue: null,
          livePinBanner: null,
          previewBanner: null,
        });
        const inspector = buildShotInspectorModel({
          ...scenario,
          shot: programShot("s1", 0, 5, "cam-1"),
        });
        expect(inspector.visible).toBe(false);
        expect(inspector.hasShot).toBe(false);
        expect(inspector.heading).toBe("Shot");
        expect(inspector.overlayPlaceholderVisible).toBe(false);
      }
    });
  });

  describe("buildDirectTheShowCard", () => {
    const card = (
      cameras: ProgramCameraView[],
      over: { mode?: ProgramMode; shots?: typeof SAMPLE_SHOTS } = {},
      cardDismissed = false,
      hasVideo = true,
    ) =>
      buildDirectTheShowCard({
        hasVideo,
        program: program(cameras, {
          mode: over.mode ?? "manual",
          shots: over.shots ?? [],
        }),
        cardDismissed,
      });

    it("modes are exactly auto and manual", () => {
      expect([...PROGRAM_MODES]).toEqual(["auto", "manual"]);
    });

    it("shows for a fresh manual project with two synced cameras and no shots", () => {
      expect(card(makeCameras(3, [2]))).toEqual({
        visible: true,
        title: "Direct the show",
        ctaLabel: "Direct the show",
        secondaryLabel: "Keep manual",
        summary:
          "Automatically switch 2 synced cameras by active speaker, then review any cut.",
        syncedCameraCount: 2,
        unsyncedCount: 1,
        hiddenReason: null,
      });
    });

    it("hides in auto and once any shot exists", () => {
      const two = makeCameras(2);
      expect(card(two, { mode: "auto" }).hiddenReason).toBe("directing");
      expect(card(two, { shots: SAMPLE_SHOTS }).hiddenReason).toBe(
        "already_directed",
      );
      expect(card(two, {}, true).hiddenReason).toBe("dismissed");
    });

    it("returns deterministic hiddenReason precedence across the other states", () => {
      expect(card([], {}, true, false)).toMatchObject({
        visible: false,
        hiddenReason: "audio_only",
        syncedCameraCount: 0,
        unsyncedCount: 0,
      });
      expect(card([], { mode: "auto" }, true).hiddenReason).toBe("no_cameras");
      expect(card(makeCameras(1), { mode: "auto" }, true)).toMatchObject({
        hiddenReason: "single_camera_only",
        syncedCameraCount: 1,
      });
      expect(card(makeCameras(2, [1]), { mode: "auto" }, true)).toMatchObject({
        hiddenReason: "waiting_for_sync",
        syncedCameraCount: 1,
        unsyncedCount: 1,
        summary: "Waiting for 1 camera to finish syncing.",
      });
      expect(card(makeCameras(3, [0, 1]))).toMatchObject({
        hiddenReason: "waiting_for_sync",
        unsyncedCount: 2,
        summary: "Waiting for 2 cameras to finish syncing.",
      });
    });
  });

  describe("buildAngleStripItems", () => {
    it("assigns hotkey hints 1..9 and null for cameras 10..12, plus Wide (W) and Grid (G)", () => {
      const cams = makeCameras(12, [1]);
      const baseState = createProgramSwitchState({ hasVideo: true });
      const strip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: baseState,
        activeCameraId: "cam-1",
      });

      expect(strip.visible).toBe(true);
      expect(strip.syncedCount).toBe(11);
      expect(strip.unsyncedCount).toBe(1);
      expect(strip.items.slice(14).map((i) => [i.label, i.hotkeyHint])).toEqual(
        [5, 6, 7, 8, 9].map((size) => [`${String(size)}-up`, null]),
      );
      const camItems = strip.items.slice(0, 12);
      expect(camItems.map((i) => i.hotkeyHint)).toEqual([
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "8",
        "9",
        null,
        null,
        null,
      ]);
      expect(camItems[0]).toMatchObject({
        tileKind: "camera",
        synced: true,
        disabled: false,
        statusLabel: null,
        isActive: true,
        isLivePinned: false,
        isPreviewing: false,
      });
      expect(camItems[0]?.ariaLabel).toBe("Camera 1, Shortcut 1, Active");
      expect(camItems[1]).toMatchObject({
        tileKind: "camera",
        synced: false,
        disabled: true,
        statusLabel: "Unsynced",
        isActive: false,
      });
      expect(camItems[1]?.ariaLabel).toBe("Camera 2, Shortcut 2, Unsynced");
      expect(strip.items[12]).toMatchObject({
        tileKind: "wide",
        label: "Wide",
        hotkeyHint: "W",
        isActive: false,
        isLivePinned: false,
      });
      expect(strip.items[13]).toMatchObject({
        tileKind: "grid",
        label: "Grid",
        hotkeyHint: "G",
        isActive: false,
        isLivePinned: false,
        gridLayout: "split_2up",
      });
      expect(
        buildAngleStripItems({
          hasVideo: true,
          cameras: cams.slice(0, 2),
          switchState: baseState,
          includeLayoutTiles: false,
        }).items,
      ).toHaveLength(2);
    });

    it("gives every grid past 4-up its own button and leaves Grid to the cycle", () => {
      const cams = makeCameras(8, [7]);
      const grids = (input: {
        readonly activeLayout?: ProgramLayout;
        readonly switchState?: ProgramSwitchState;
      }) =>
        buildAngleStripItems({
          hasVideo: true,
          cameras: cams,
          switchState: createProgramSwitchState({ hasVideo: true }),
          activeCameraId: "cam-1",
          ...input,
        })
          .items.filter((item) => item.tileKind === "grid")
          .map((item) => [
            item.ariaLabel,
            item.gridLayout,
            item.isActive,
            item.isLivePinned,
          ]);
      expect(grids({ activeLayout: "grid_7up" })).toEqual([
        // It still says what a press would show.
        ["Grid layout, Shortcut G", "split_2up", false, false],
        ["5-up layout", "grid_5up", false, false],
        ["6-up layout", "grid_6up", false, false],
        ["7-up layout, Active", "grid_7up", true, false],
      ]);
      expect(
        grids({
          switchState: live("cam-1", ["cam-2", "cam-3", "cam-4", "cam-5"]),
        }).map(([, , active, pinned]) => [active, pinned]),
      ).toEqual([
        [false, false],
        [true, true],
        [false, false],
        [false, false],
      ]);
      // A shot keeps the button of its grid when a camera has stopped syncing.
      expect(grids({ activeLayout: "grid_8up" }).at(-1)).toEqual([
        "8-up layout, Active",
        "grid_8up",
        true,
        false,
      ]);
    });

    it("reflects activeLayout, live pins (camera/wide/grid), and Alt-preview accurately", () => {
      const cams = makeCameras(3);
      const wideState: ProgramSwitchState = {
        ...live("cam-1", [], "wide"),
        previewCameraIndex: 2,
      };
      const wideStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: wideState,
        activeCameraId: "cam-2",
      });
      expect(wideStrip.items[0]).toMatchObject({
        isActive: false,
        isLivePinned: false,
      });
      expect(wideStrip.items[1]?.isActive).toBe(false);
      expect(wideStrip.items[2]).toMatchObject({
        isPreviewing: true,
        isActive: false,
      });
      expect(wideStrip.items[3]).toMatchObject({
        tileKind: "wide",
        isActive: true,
        isLivePinned: true,
      });
      expect(wideStrip.items[4]).toMatchObject({
        tileKind: "grid",
        isActive: false,
        isLivePinned: false,
      });

      const gridStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: live("cam-1", ["cam-2", "cam-3"]),
      });
      expect(gridStrip.items[4]).toMatchObject({
        tileKind: "grid",
        isActive: true,
        isLivePinned: true,
        gridLayout: "grid_3up",
      });
      expect(gridStrip.items[0]?.isLivePinned).toBe(false);

      const camPinStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: live("cam-2"),
        activeCameraId: "cam-1",
        activeLayout: "wide",
      });
      expect(camPinStrip.items[0]?.isActive).toBe(false);
      expect(camPinStrip.items[1]).toMatchObject({
        isActive: true,
        isLivePinned: true,
      });
      expect(camPinStrip.items[3]?.isActive).toBe(false);

      const layoutOnlyStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: createProgramSwitchState({ hasVideo: true }),
        activeCameraId: "cam-1",
        activeLayout: "split_2up",
      });
      expect(layoutOnlyStrip.items[0]?.isActive).toBe(false);
      expect(layoutOnlyStrip.items[4]).toMatchObject({
        tileKind: "grid",
        isActive: true,
        isLivePinned: false,
        gridLayout: "split_2up",
      });
    });
  });

  describe("buildProgramToolbarState", () => {
    it("builds mode options, review queue, live-pin banner, and preview banner with fallback", () => {
      const cams = makeCameras(2);
      const toolbar = buildProgramToolbarState({
        hasVideo: true,
        program: program(cams, { mode: "auto", shots: SAMPLE_SHOTS }),
        switchState: { ...live("cam-1"), previewCameraIndex: 1 },
        currentReviewShotId: "s4",
      });

      expect(toolbar.visible).toBe(true);
      expect(toolbar.programMode).toBe("auto");
      expect(toolbar.modeOptions.map((o) => o.mode)).toEqual([
        ...PROGRAM_MODES,
      ]);
      expect(toolbar.modeOptions.map((o) => o.selected)).toEqual([true, false]);
      expect(
        toolbar.modeOptions.every(
          (o) => o.label.length > 0 && o.description.length > 0,
        ),
      ).toBe(true);
      expect(toolbar.reviewQueue).toMatchObject({
        unreviewedCount: 2,
        totalAutoCount: 3,
        bannerLabel: "Director made 2 switches · Review",
        currentShotId: "s4",
        currentIndex: 1,
        canPrev: true,
        canNext: false,
      });
      expect(toolbar.livePinBanner).toBe("Live pin active · Esc to end");
      expect(toolbar.previewBanner).toBe("Previewing Camera 2 · Esc to return");

      const removedCamToolbar = buildProgramToolbarState({
        hasVideo: true,
        program: program(cams, { mode: "manual", shots: [] }),
        switchState: {
          ...createProgramSwitchState({ hasVideo: true }),
          previewCameraIndex: 3,
        },
      });
      expect(removedCamToolbar.livePinBanner).toBeNull();
      expect(removedCamToolbar.previewBanner).toBe(
        "Previewing Camera 4 · Esc to return",
      );
      expect(removedCamToolbar.reviewQueue?.bannerLabel).toBe(
        "All director switches reviewed",
      );
    });
  });

  describe("buildShotInspectorModel", () => {
    it("returns empty selected-shot state when shot is null on a video project", () => {
      const model = buildShotInspectorModel({
        hasVideo: true,
        cameras: makeCameras(2),
        shot: null,
      });
      expect(model).toMatchObject({
        visible: true,
        hasShot: false,
        heading: "Shot",
        whyHeading: "Why this angle",
        shotId: null,
        source: null,
        title: "No shot at the playhead",
        explanation:
          "Move the playhead onto a shot to inspect its angle choice.",
        lockedBy: null,
        canPin: false,
        canUnpin: false,
        canMarkReviewed: false,
        overlayPlaceholderVisible: true,
      });
    });

    it("composes explainShotAngle, the server lock, and action flags for an active shot", () => {
      const cams = makeCameras(3);
      const cutLead = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s1", 10, 14.25, "cam-2", {
          reason: "cut_lead",
          locked_by: "comment",
        }),
        extras: {
          commentCount: 2,
          cutLeadMs: 140,
          overlayCount: 1,
          speakerName: "Sam",
        },
      });
      expect(cutLead).toMatchObject({
        visible: true,
        hasShot: true,
        cameraLabel: "Camera 2",
        speakerName: "Sam",
        reasonCode: "cut_lead",
        title: "Early speaker cut",
        explanation: "Cut 140 ms early as Sam began.",
        lockBadge: "Has comment",
        lockedBy: "comment",
        lockStatus: "Locked by comment",
        durationSec: 4.25,
        durationLabel: "4.3 s",
        layout: "single",
        canPin: true,
        canUnpin: false,
        canMarkReviewed: true,
        commentCount: 2,
        overlayCount: 1,
      });

      const pinnedShot = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s2", 0, 3, "cam-1", {
          source: "pinned",
          reviewed: true,
          reason: "layout_override",
          also: ["cam-2"],
          layout: 2,
          locked_by: "pin",
        }),
      });
      expect(pinnedShot).toMatchObject({
        cameraLabel: "2-up split",
        explanation: "Showing the 2-up split layout for this shot.",
        layout: "split_2up",
        lockedBy: "pin",
        lockBadge: "Pinned",
        lockStatus: "Locked by pin",
        canPin: false,
        canUnpin: true,
        canMarkReviewed: false,
      });

      const reviewed = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s3", 3, 6, "cam-1", {
          reviewed: true,
          reason: "no_camera_slate",
          locked_by: "reviewed",
        }),
      });
      expect(reviewed).toMatchObject({
        reasonCode: "no_camera_slate",
        lockedBy: "reviewed",
        lockBadge: "Reviewed",
        lockStatus: "Locked by review",
        canMarkReviewed: false,
      });

      const unexplained = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s4", 6, 8, "cam-1", { source: "pinned" }),
      });
      expect(unexplained.reasonCode).toBe("manual_pin");
    });
  });

  describe("what the server sends is enough", () => {
    const wideA = [
      programCamera("camA", { wide: true }),
      programCamera("camB"),
    ];
    const strip = (switchState: ProgramSwitchState) =>
      buildAngleStripItems({
        hasVideo: true,
        cameras: wideA,
        switchState,
      });

    it("lights only the tile that was pressed", () => {
      const wide = strip(live("camA", [], "wide"));
      expect(wide.items.filter((i) => i.isLivePinned).map((i) => i.id)).toEqual(
        ["layout:wide"],
      );
      const one = strip(live("camA"));
      expect(one.items.filter((i) => i.isLivePinned).map((i) => i.id)).toEqual([
        "camA",
      ]);
      expect(one.items[2]?.isActive).toBe(false);
    });

    it("shows the layout the next G would pick when no grid is live", () => {
      const three = makeCameras(3);
      const idle = createProgramSwitchState({ hasVideo: true });
      const gridTile = (state: ProgramSwitchState) =>
        buildAngleStripItems({
          hasVideo: true,
          cameras: three,
          switchState: state,
        }).items[4]?.gridLayout;
      expect(gridTile(idle)).toBe("split_2up");
      expect(gridTile({ ...idle, activeGridLayout: "split_2up" })).toBe(
        "grid_3up",
      );
      expect(gridTile({ ...idle, activeGridLayout: "grid_3up" })).toBe(
        "split_2up",
      );
    });

    it("renders a blank label as Camera N and a blank reason as the default", () => {
      const cams = [
        programCamera("camA", { label: "" }),
        programCamera("camB", { label: "  " }),
      ];
      const items = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: createProgramSwitchState({ hasVideo: true }),
      }).items;
      expect(items.slice(0, 2).map((i) => i.label)).toEqual([
        "Camera 1",
        "Camera 2",
      ]);
      expect(items[0]?.ariaLabel).toBe("Camera 1, Shortcut 1");
      const blank = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s1", 0, 4, "camA", { reason: "" }),
      });
      const none = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: programShot("s1", 0, 4, "camA", { reason: null }),
      });
      expect(blank).toEqual(none);
      expect(blank.cameraLabel).toBe("Camera 1");
    });
  });

  describe("RangeError validation guards", () => {
    it("rejects malformed inputs, prototype keys, duplicate camera ids, and invalid bounds", () => {
      const validCams = makeCameras(2);
      const validState = createProgramSwitchState({ hasVideo: true });
      const dupes = [
        programCamera("c1", { label: "A" }),
        programCamera("c1", { label: "B" }),
      ];

      expect(() =>
        buildDirectTheShowCard(
          null as unknown as Parameters<typeof buildDirectTheShowCard>[0],
        ),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectTheShowCard({
          hasVideo: true,
          program: program(dupes),
          cardDismissed: false,
        }),
      ).toThrow(RangeError);
      for (const bad of ["toString", "__proto__", "assisted"]) {
        expect(() =>
          buildDirectTheShowCard({
            hasVideo: true,
            program: program(validCams, { mode: bad as ProgramMode }),
            cardDismissed: false,
          }),
        ).toThrow(RangeError);
      }
      expect(() =>
        buildAngleStripItems({
          hasVideo: true,
          cameras: validCams,
          switchState: {
            ...validState,
            activeGridLayout:
              "constructor" as unknown as ProgramSwitchState["activeGridLayout"],
          },
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildAngleStripItems({
          hasVideo: true,
          cameras: validCams,
          switchState: validState,
          activeLayout: "toString" as unknown as "wide",
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildAngleStripItems({
          hasVideo: true,
          cameras: validCams,
          switchState: { ...validState, previewCameraIndex: -1 },
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildProgramToolbarState({
          hasVideo: false,
          program: {
            ...program(validCams),
            shots: "bad" as unknown as typeof SAMPLE_SHOTS,
          },
          switchState: validState,
        }),
      ).toThrow(RangeError);

      const inspect = (
        shot = programShot("s1", 0, 5, "cam-1"),
        extras: ShotInspectorExtras = {},
      ) =>
        buildShotInspectorModel({
          hasVideo: true,
          cameras: validCams,
          shot,
          extras,
        });
      expect(() => inspect(programShot("s1", 10, 5, "cam-1"))).toThrow(
        RangeError,
      );
      for (const bad of [
        { commentCount: -1 },
        { overlayCount: 1.5 },
        { cutLeadMs: -10 },
      ])
        expect(() =>
          inspect(
            programShot("s1", 0, 5, "cam-1", { reason: "cut_lead" }),
            bad,
          ),
        ).toThrow(RangeError);
    });
  });
});
