import { describe, expect, it } from "vitest";
import {
  buildMarkShotsReviewedPayload,
  buildPinShotPayload,
  buildSetProgramModePayload,
  buildSetShotAnglePayload,
  buildUnpinShotsPayload,
  createEpisodeState,
  reduceDirectTheShow,
  reduceReangleShot,
  resolveEndLivePinTransition,
} from "./programEpisodeState";
import type {
  ProgramCameraDescriptor,
  ShotInspectorInputData,
} from "./videoProgramViewModel";

const CAMERAS: readonly ProgramCameraDescriptor[] = [
  { cameraId: "cam-1", label: "Host", synced: true, speakerName: "Alice" },
  { cameraId: "cam-2", label: "Guest", synced: true, speakerName: "Bob" },
  { cameraId: "cam-3", label: "Overhead", synced: true },
];

const SHOTS: readonly ShotInspectorInputData[] = [
  {
    shotId: "shot-auto-1",
    startSec: 0,
    endSec: 5,
    origin: "auto",
    kind: "camera",
    cameraId: "cam-1",
    layout: "single",
    reason: "active_speaker",
    pinned: false,
    reviewed: false,
    speakerName: "Alice",
  },
  {
    shotId: "shot-auto-2",
    startSec: 5,
    endSec: 12,
    origin: "auto",
    kind: "camera",
    cameraId: "cam-2",
    layout: "single",
    reason: "cut_lead",
    pinned: false,
    reviewed: false,
    speakerName: "Bob",
  },
];

describe("programEpisodeState document command builders and reducers", () => {
  it("maps ProgramMode variants to exact SetProgramMode wire payloads", () => {
    expect(buildSetProgramModePayload("auto_director")).toEqual({
      mode: "auto",
    });
    expect(buildSetProgramModePayload("assisted")).toEqual({ mode: "auto" });
    expect(buildSetProgramModePayload("manual")).toEqual({ mode: "manual" });
  });

  it("builds valid PinShot payloads and rejects missing cameras or non-positive spans", () => {
    expect(
      buildPinShotPayload({
        cameraId: " cam-1 ",
        startSec: 1.5,
        endSec: 6.25,
        alsoCameraIds: ["cam-1", " cam-2 ", "cam-2", "", "cam-3"],
      }),
    ).toEqual({
      cam: "cam-1",
      start: 1.5,
      end: 6.25,
      also: ["cam-2", "cam-3"],
    });

    expect(
      buildPinShotPayload({ cameraId: null, startSec: 0, endSec: 5 }),
    ).toBeNull();
    expect(
      buildPinShotPayload({ cameraId: "  ", startSec: 0, endSec: 5 }),
    ).toBeNull();
    expect(
      buildPinShotPayload({ cameraId: "cam-1", startSec: 5, endSec: 5 }),
    ).toBeNull();
    expect(
      buildPinShotPayload({ cameraId: "cam-1", startSec: 6, endSec: 4 }),
    ).toBeNull();
    expect(
      buildPinShotPayload({ cameraId: "cam-1", startSec: -1, endSec: 4 }),
    ).toBeNull();
  });

  it("builds UnpinShots, SetShotAngle, and MarkShotsReviewed wire payloads cleanly", () => {
    expect(buildUnpinShotsPayload([" shot-1 ", "shot-1", ""])).toEqual({
      shot_ids: ["shot-1"],
    });
    expect(buildUnpinShotsPayload(["   "])).toBeNull();

    expect(
      buildSetShotAnglePayload(" shot-auto-1 ", " cam-2 ", [
        "cam-2",
        "cam-1",
        "cam-1",
      ]),
    ).toEqual({
      shot_id: "shot-auto-1",
      cam: "cam-2",
      also: ["cam-1"],
    });
    expect(buildSetShotAnglePayload("", "cam-2")).toBeNull();
    expect(buildSetShotAnglePayload("shot-1", "  ")).toBeNull();

    expect(buildMarkShotsReviewedPayload()).toEqual({});
    expect("shot_ids" in (buildMarkShotsReviewedPayload() ?? {})).toBe(false);
    expect(
      buildMarkShotsReviewedPayload([" shot-auto-1 ", "shot-auto-1"]),
    ).toEqual({ shot_ids: ["shot-auto-1"] });
    expect(buildMarkShotsReviewedPayload([])).toBeNull();
  });

  it("re-angles a shot to a single camera or multi-camera layout and marks it pinned", () => {
    const base = createEpisodeState(
      "/ep/project.sharecut",
      true,
      false,
      "auto_director",
      SHOTS,
    );
    const updated = reduceReangleShot(
      base,
      "shot-auto-1",
      "cam-2",
      [],
      CAMERAS,
    );
    expect(updated.selectedShotId).toBe("shot-auto-1");
    expect(updated.shots[0]).toMatchObject({
      shotId: "shot-auto-1",
      origin: "pinned",
      cameraId: "cam-2",
      layout: "single",
      reason: "manual_pin",
      speakerName: "Bob",
      pinned: true,
      lockedBy: "pin",
    });
    expect(updated.shots[1]).toEqual(SHOTS[1]);

    const gridReangled = reduceReangleShot(
      base,
      "shot-auto-2",
      "cam-1",
      ["cam-2", "cam-1"],
      CAMERAS,
    );
    expect(gridReangled.shots[1]).toMatchObject({
      origin: "pinned",
      cameraId: "cam-1",
      layout: "split_2up",
      reason: "layout_override",
      pinned: true,
    });

    expect(reduceReangleShot(base, "missing", "cam-2")).toBe(base);
    expect(reduceReangleShot(base, "shot-auto-1", "  ")).toBe(base);
  });

  it("derives PinShot payloads from valid live-pin closures and ignores zero-span or wide pins", () => {
    const base = createEpisodeState(
      "/ep/project.sharecut",
      true,
      true,
      "auto_director",
      [],
    );
    const withCamPin = {
      ...base,
      switchState: {
        ...base.switchState,
        activeLivePin: {
          target: {
            kind: "camera" as const,
            cameraIndex: 1,
            cameraId: "cam-2",
          },
          startedAtSec: 4,
        },
      },
    };
    const closedCam = resolveEndLivePinTransition(withCamPin, 9.5, CAMERAS);
    expect(closedCam.pinPayload).toEqual({
      cam: "cam-2",
      start: 4,
      end: 9.5,
      also: [],
    });
    expect(closedCam.state.shots).toHaveLength(1);

    const closedZeroSpan = resolveEndLivePinTransition(withCamPin, 4, CAMERAS);
    expect(closedZeroSpan.pinPayload).toBeNull();

    const withWidePin = {
      ...base,
      switchState: {
        ...base.switchState,
        activeLivePin: { target: { kind: "wide" as const }, startedAtSec: 2 },
      },
    };
    expect(
      resolveEndLivePinTransition(withWidePin, 6, CAMERAS).pinPayload,
    ).toBeNull();

    const directed = reduceDirectTheShow(base, CAMERAS, 16);
    expect(directed.directorHasRun).toBe(true);
    expect(directed.shots.length).toBeGreaterThan(0);
  });
});
