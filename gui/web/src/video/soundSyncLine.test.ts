import { describe, expect, it } from "vitest";
import type { CamerasImportResult } from "../api";
import { cameraImportResult } from "../test/videoIngestFixtures";
import { cameraImportLines, camerasImportLine } from "./soundSyncLine";

const nothing: CamerasImportResult = {
  imported: [],
  new_people: [],
  sound_notes: [],
  present: [],
  refused: [],
  synced: [],
  not_heard: [],
  missing: [],
  changed: [],
  by_timecode: [],
  to_check: [],
  sync_failed: false,
};

describe("cameraImportLines", () => {
  it("says what came in, then what its sound said", () => {
    expect(cameraImportLines(cameraImportResult({ files: 2 }))).toEqual([
      "Imported 2 files for Host camera.",
      "Host camera is in sync.",
    ]);
    expect(cameraImportLines(cameraImportResult({ sound: null }))).toEqual([
      "Imported 1 file for Host camera.",
    ]);
  });

  it("says nothing of the sound of a camera that was undone while it was listened to", () => {
    const sound = {
      synced: [],
      not_heard: [],
      missing: [],
      changed: [],
      by_timecode: [],
      to_check: [],
    };
    expect(cameraImportLines(cameraImportResult({ sound }))).toEqual([
      "Imported 1 file for Host camera.",
    ]);
  });

  it("says how to go on when the camera is in and not lined up", () => {
    expect(
      cameraImportLines(cameraImportResult({ sound: null, sync_failed: true })),
    ).toEqual([
      "Imported 1 file for Host camera.",
      "ShareCut couldn't line it up. Press its Sync button to try again.",
    ]);
    expect(
      cameraImportLines(
        cameraImportResult({ sound: null, sync_cancelled: true }),
      ),
    ).toEqual([
      "Imported 1 file for Host camera.",
      "Cancelled before it was lined up with the sound. Press its Sync button to do that.",
    ]);
  });
});

describe("camerasImportLine", () => {
  it("tells new people from cameras of people who were in the show", () => {
    expect(
      camerasImportLine({
        ...nothing,
        imported: ["Ann", "Bob"],
        new_people: ["Bob"],
        sound_notes: ["The sound of bob.mkv stops at 0:30 instead of 1:00."],
        synced: ["Ann"],
      }),
    ).toBe(
      "Added Bob with their sound and camera. The sound of bob.mkv stops at 0:30 instead of 1:00. Imported Ann. Ann is in sync.",
    );
  });

  it("says what came of everyone", () => {
    expect(
      camerasImportLine({
        ...nothing,
        imported: ["Ann", "Cy"],
        present: ["Dee"],
        refused: [{ label: "Bob", reason: "The disk is full." }],
        synced: ["Ann"],
        not_heard: ["Cy"],
      }),
    ).toBe(
      "Imported Ann and Cy. Dee was in the show already. Bob wasn't imported: The disk is full. Ann is in sync. ShareCut couldn't match the sound of Cy to the recording. Type a manual offset, then press its Sync button.",
    );
  });

  it("says how to go on when the cameras are in and not lined up", () => {
    expect(
      camerasImportLine({ ...nothing, imported: ["Ann"], sync_failed: true }),
    ).toBe(
      "Imported Ann. ShareCut couldn't line them up. Press Sync all cameras to try again.",
    );
  });

  it("doesn't call cameras in sync that nobody listened to", () => {
    expect(camerasImportLine({ ...nothing, present: ["Ann", "Bob"] })).toBe(
      "Ann and Bob were in the show already.",
    );
  });

  it("says what to do about a file that can't be opened", () => {
    expect(camerasImportLine({ ...nothing, missing: ["Ann"] })).toBe(
      "ShareCut can't open Ann, or the recording it follows. Find the file again, then press Sync.",
    );
  });

  it("says which cameras were changed meanwhile, and how to use their sound", () => {
    expect(camerasImportLine({ ...nothing, changed: ["Ann"] })).toBe(
      "Ann was changed while ShareCut listened, so it stays as it is now. To use its sound instead, press its Sync button.",
    );
    expect(camerasImportLine({ ...nothing, changed: ["Ann", "Bob"] })).toBe(
      "Ann and Bob were changed while ShareCut listened, so they stay as they are now. To use their sound instead, press each one's own Sync button.",
    );
  });

  it("tells a place by timecode from one that nobody confirmed", () => {
    expect(camerasImportLine({ ...nothing, by_timecode: ["Wide"] })).toBe(
      "Wide is in place by its timecode, to about a frame. Check it once in Monitor.",
    );
    expect(
      camerasImportLine({ ...nothing, by_timecode: ["Wide", "Close"] }),
    ).toBe(
      "Wide and Close are in place by their timecodes, to about a frame. Check them once in Monitor.",
    );
    expect(camerasImportLine({ ...nothing, to_check: ["Wide"] })).toBe(
      "ShareCut found a place for Wide by timecode, but nothing else confirms it. Press Use this place, then check the picture in Monitor.",
    );
  });
});
