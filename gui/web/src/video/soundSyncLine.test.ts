import { describe, expect, it } from "vitest";
import type { CamerasImportResult } from "../api";
import { camerasImportLine } from "./soundSyncLine";

const nothing: CamerasImportResult = {
  imported: [],
  present: [],
  refused: [],
  synced: [],
  not_heard: [],
  missing: [],
  sync_failed: false,
};

describe("camerasImportLine", () => {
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
});
