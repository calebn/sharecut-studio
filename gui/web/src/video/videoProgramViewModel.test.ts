import { describe, expect, it } from "vitest";
import {
  createProgramSwitchState,
  type DirectorReviewShotInput,
  type ProgramSwitchState,
} from "./programSwitchState";
import {
  buildAngleStripItems,
  buildDirectTheShowCard,
  buildProgramToolbarState,
  buildShotInspectorModel,
  PROGRAM_MODES,
  type ProgramCameraDescriptor,
  type ProgramMode,
} from "./videoProgramViewModel";

function makeCameras(
  count: number,
  unsyncedIndices: number[] = [],
): ProgramCameraDescriptor[] {
  const unsynced = new Set(unsyncedIndices);
  return Array.from({ length: count }, (_, idx) => ({
    cameraId: `cam-${String(idx + 1)}`,
    label: `Camera ${String(idx + 1)}`,
    synced: !unsynced.has(idx),
    speakerName: idx === 0 ? "Alex" : idx === 1 ? "Sam" : undefined,
  }));
}

const SAMPLE_SHOTS: readonly DirectorReviewShotInput[] = [
  {
    id: "s1",
    startSec: 0,
    endSec: 5,
    origin: "pinned",
    kind: "camera",
    reviewed: false,
  },
  {
    id: "s2",
    startSec: 5,
    endSec: 12,
    origin: "auto",
    kind: "camera",
    reviewed: true,
  },
  {
    id: "s3",
    startSec: 12,
    endSec: 18,
    origin: "auto",
    kind: "camera",
    reviewed: false,
  },
  {
    id: "s4",
    startSec: 18,
    endSec: 22,
    origin: "auto",
    kind: "hold",
    reviewed: false,
  },
];

describe("videoProgramViewModel", () => {
  describe("audio-only sovereignty", () => {
    it("hides all 4 view models when hasVideo is false or cameras are empty", () => {
      const twoCams = makeCameras(2);
      const switchState = createProgramSwitchState({ hasVideo: false });

      for (const scenario of [
        { hasVideo: false, cameras: twoCams },
        { hasVideo: true, cameras: [] as ProgramCameraDescriptor[] },
      ]) {
        const card = buildDirectTheShowCard({
          ...scenario,
          directorHasRun: false,
          cardDismissed: false,
          programMode: "auto_director",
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
            ...scenario,
            programMode: "auto_director",
            switchState,
            shots: SAMPLE_SHOTS,
          }),
        ).toEqual({
          visible: false,
          programMode: "auto_director",
          modeOptions: [],
          reviewQueue: null,
          livePinBanner: null,
          previewBanner: null,
        });

        const inspector = buildShotInspectorModel({
          ...scenario,
          shot: {
            shotId: "s1",
            startSec: 0,
            endSec: 5,
            origin: "auto",
            kind: "camera",
            cameraId: "cam-1",
            reason: "active_speaker",
            pinned: false,
            reviewed: false,
          },
        });
        expect(inspector.visible).toBe(false);
        expect(inspector.hasShot).toBe(false);
        expect(inspector.heading).toBe("Shot");
        expect(inspector.overlayPlaceholderVisible).toBe(false);
      }
    });
  });

  describe("buildDirectTheShowCard", () => {
    it("shows the card only when >= 2 synced cameras, non-manual, not run, and not dismissed", () => {
      for (const mode of ["auto_director", "assisted"] as const) {
        const res = buildDirectTheShowCard({
          hasVideo: true,
          cameras: makeCameras(3, [2]),
          directorHasRun: false,
          cardDismissed: false,
          programMode: mode,
        });
        expect(res).toEqual({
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
      }
    });

    it("returns deterministic hiddenReason precedence across all 7 states", () => {
      const twoSynced = makeCameras(2);
      const oneOfTwoSynced = makeCameras(2, [1]);

      expect(
        buildDirectTheShowCard({
          hasVideo: false,
          cameras: [],
          directorHasRun: true,
          cardDismissed: true,
          programMode: "manual",
        }),
      ).toMatchObject({
        visible: false,
        hiddenReason: "audio_only",
        syncedCameraCount: 0,
        unsyncedCount: 0,
      });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: [],
          directorHasRun: true,
          cardDismissed: true,
          programMode: "manual",
        }),
      ).toMatchObject({ visible: false, hiddenReason: "no_cameras" });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: makeCameras(1),
          directorHasRun: true,
          cardDismissed: true,
          programMode: "manual",
        }),
      ).toMatchObject({
        visible: false,
        hiddenReason: "single_camera_only",
        syncedCameraCount: 1,
      });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: oneOfTwoSynced,
          directorHasRun: true,
          cardDismissed: true,
          programMode: "manual",
        }),
      ).toMatchObject({
        visible: false,
        hiddenReason: "waiting_for_sync",
        syncedCameraCount: 1,
        unsyncedCount: 1,
        summary: "Waiting for 1 camera to finish syncing.",
      });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: makeCameras(3, [0, 1]),
          directorHasRun: false,
          cardDismissed: false,
          programMode: "auto_director",
        }),
      ).toMatchObject({
        visible: false,
        hiddenReason: "waiting_for_sync",
        syncedCameraCount: 1,
        unsyncedCount: 2,
        summary: "Waiting for 2 cameras to finish syncing.",
      });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: twoSynced,
          directorHasRun: true,
          cardDismissed: true,
          programMode: "manual",
        }),
      ).toMatchObject({ visible: false, hiddenReason: "manual_mode" });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: twoSynced,
          directorHasRun: true,
          cardDismissed: true,
          programMode: "auto_director",
        }),
      ).toMatchObject({ visible: false, hiddenReason: "already_directed" });

      expect(
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: twoSynced,
          directorHasRun: false,
          cardDismissed: true,
          programMode: "auto_director",
        }),
      ).toMatchObject({ visible: false, hiddenReason: "dismissed" });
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
      expect(strip.items).toHaveLength(14);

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
      expect(camItems[0]?.ariaLabel).toBe("Camera 1, Alex, Shortcut 1, Active");

      expect(camItems[1]).toMatchObject({
        tileKind: "camera",
        synced: false,
        disabled: true,
        statusLabel: "Unsynced",
        isActive: false,
      });
      expect(camItems[1]?.ariaLabel).toBe(
        "Camera 2, Sam, Shortcut 2, Unsynced",
      );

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

      const noLayout = buildAngleStripItems({
        hasVideo: true,
        cameras: cams.slice(0, 2),
        switchState: baseState,
        includeLayoutTiles: false,
      });
      expect(noLayout.items).toHaveLength(2);
    });

    it("reflects activeLayout, live pins (camera/wide/grid), and Alt-preview accurately", () => {
      const cams = makeCameras(3);
      const wideState: ProgramSwitchState = {
        ...createProgramSwitchState({ hasVideo: true }),
        activeLivePin: { target: { kind: "wide" }, startedAtSec: 3 },
        previewCameraIndex: 2,
      };
      const wideStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: wideState,
        activeCameraId: "cam-1",
      });
      expect(wideStrip.items[0]?.isActive).toBe(false);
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

      const gridLiveState: ProgramSwitchState = {
        ...createProgramSwitchState({
          hasVideo: true,
          activeGridLayout: "grid_3up",
        }),
        activeLivePin: {
          target: { kind: "grid", layout: "grid_4up" },
          startedAtSec: 1,
        },
      };
      const gridStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: gridLiveState,
      });
      expect(gridStrip.items[4]).toMatchObject({
        tileKind: "grid",
        isActive: true,
        isLivePinned: true,
        gridLayout: "grid_4up",
      });

      const camPinState: ProgramSwitchState = {
        ...createProgramSwitchState({ hasVideo: true }),
        activeLivePin: {
          target: { kind: "camera", cameraIndex: 1, cameraId: "cam-2" },
          startedAtSec: 2,
        },
      };
      const camPinStrip = buildAngleStripItems({
        hasVideo: true,
        cameras: cams,
        switchState: camPinState,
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
      const state: ProgramSwitchState = {
        ...createProgramSwitchState({ hasVideo: true }),
        activeLivePin: { target: { kind: "wide" }, startedAtSec: 4 },
        previewCameraIndex: 1,
      };
      const toolbar = buildProgramToolbarState({
        hasVideo: true,
        programMode: "assisted",
        cameras: cams,
        switchState: state,
        shots: SAMPLE_SHOTS,
        currentReviewShotId: "s4",
      });

      expect(toolbar.visible).toBe(true);
      expect(toolbar.programMode).toBe("assisted");
      expect(toolbar.modeOptions.map((o) => o.mode)).toEqual([
        ...PROGRAM_MODES,
      ]);
      expect(toolbar.modeOptions.map((o) => o.selected)).toEqual([
        false,
        true,
        false,
      ]);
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
        programMode: "manual",
        cameras: cams,
        switchState: {
          ...createProgramSwitchState({ hasVideo: true }),
          previewCameraIndex: 3,
        },
        shots: [],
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
      expect(model).toEqual({
        visible: true,
        hasShot: false,
        heading: "Shot",
        whyHeading: "Why this angle",
        shotId: null,
        origin: null,
        kind: null,
        cameraId: null,
        cameraLabel: null,
        layout: null,
        speakerName: null,
        title: "No shot selected",
        explanation: "Move the playhead to a shot to inspect its angle choice.",
        detail: "",
        lockBadge: null,
        reasonCode: null,
        durationSec: 0,
        durationLabel: "0.0 s",
        lockedBy: null,
        lockStatus: null,
        pinned: false,
        reviewed: false,
        canPin: false,
        canUnpin: false,
        canMarkReviewed: false,
        commentCount: 0,
        overlayPlaceholderVisible: true,
        overlayCount: 0,
      });
    });

    it("composes explainShotAngle, lock precedence, and action flags for an active shot", () => {
      const cams = makeCameras(2);
      const cutLead = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: {
          shotId: "s1",
          startSec: 10,
          endSec: 14.25,
          origin: "auto",
          kind: "camera",
          cameraId: "cam-2",
          layout: "single",
          reason: "cut_lead",
          pinned: false,
          reviewed: false,
          commentCount: 2,
          cutLeadMs: 140,
          overlayCount: 1,
        },
      });
      expect(cutLead).toMatchObject({
        visible: true,
        hasShot: true,
        heading: "Shot",
        whyHeading: "Why this angle",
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
        canPin: true,
        canUnpin: false,
        canMarkReviewed: true,
        commentCount: 2,
        overlayPlaceholderVisible: true,
        overlayCount: 1,
      });

      const pinnedShot = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: {
          shotId: "s2",
          startSec: 0,
          endSec: 3,
          origin: "pinned",
          kind: "camera",
          layout: "wide",
          reason: "layout_override",
          pinned: true,
          reviewed: true,
          commentCount: 1,
        },
      });
      expect(pinnedShot).toMatchObject({
        cameraLabel: "Wide",
        explanation: "Showing the Wide layout for this shot.",
        lockedBy: "pin",
        lockBadge: "Pinned",
        lockStatus: "Locked by pin",
        canPin: false,
        canUnpin: true,
        canMarkReviewed: false,
      });

      const reviewedOverride = buildShotInspectorModel({
        hasVideo: true,
        cameras: cams,
        shot: {
          shotId: "s3",
          startSec: 3,
          endSec: 6,
          origin: "auto",
          kind: "no_camera",
          reason: "no_camera_slate",
          pinned: false,
          reviewed: true,
        },
      });
      expect(reviewedOverride).toMatchObject({
        reasonCode: "no_camera_slate",
        lockedBy: "reviewed",
        lockBadge: "Reviewed",
        lockStatus: "Locked by review",
        canMarkReviewed: false,
      });
    });
  });

  describe("RangeError validation guards", () => {
    it("rejects malformed inputs, prototype keys, duplicate cameraIds, and invalid bounds", () => {
      const validCams = makeCameras(2);
      const validState = createProgramSwitchState({ hasVideo: true });

      expect(() =>
        buildDirectTheShowCard(
          null as unknown as Parameters<typeof buildDirectTheShowCard>[0],
        ),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: [
            { cameraId: "c1", label: "A", synced: true },
            { cameraId: "c1", label: "B", synced: true },
          ],
          directorHasRun: false,
          cardDismissed: false,
          programMode: "auto_director",
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: validCams,
          directorHasRun: false,
          cardDismissed: false,
          programMode: "toString" as unknown as ProgramMode,
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildDirectTheShowCard({
          hasVideo: true,
          cameras: validCams,
          directorHasRun: false,
          cardDismissed: false,
          programMode: "__proto__" as unknown as ProgramMode,
        }),
      ).toThrow(RangeError);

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
          programMode: "auto_director",
          cameras: validCams,
          switchState: validState,
          shots: "bad" as unknown as readonly DirectorReviewShotInput[],
        }),
      ).toThrow(RangeError);

      expect(() =>
        buildShotInspectorModel({
          hasVideo: true,
          cameras: validCams,
          shot: {
            shotId: "s1",
            startSec: 10,
            endSec: 5,
            origin: "auto",
            kind: "camera",
            reason: "active_speaker",
            pinned: false,
            reviewed: false,
          },
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildShotInspectorModel({
          hasVideo: true,
          cameras: validCams,
          shot: {
            shotId: "s1",
            startSec: 0,
            endSec: 5,
            origin: "auto",
            kind: "camera",
            reason: "active_speaker",
            pinned: false,
            reviewed: false,
            commentCount: -1,
          },
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildShotInspectorModel({
          hasVideo: true,
          cameras: validCams,
          shot: {
            shotId: "s1",
            startSec: 0,
            endSec: 5,
            origin: "auto",
            kind: "camera",
            reason: "active_speaker",
            pinned: false,
            reviewed: false,
            overlayCount: 1.5,
          },
        }),
      ).toThrow(RangeError);
      expect(() =>
        buildShotInspectorModel({
          hasVideo: true,
          cameras: validCams,
          shot: {
            shotId: "s1",
            startSec: 0,
            endSec: 5,
            origin: "auto",
            kind: "camera",
            reason: "active_speaker",
            pinned: false,
            reviewed: false,
            cutLeadMs: -10,
          },
        }),
      ).toThrow(RangeError);
    });
  });
});
