import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  carryStagePrefs,
  readDeliverOutput,
  readLastStage,
  readVideoLossSeen,
  removeStagePrefs,
  writeDeliverOutput,
  writeLastStage,
  writeVideoLossSeen,
} from "./stagePref";

const SRC = "/Users/ada/Episodes/ep-12/episode.sharecut";
const DST = "/Users/ada/Archive/ep-12/episode.sharecut";

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  localStorage.clear();
});

describe("stagePref", () => {
  it("carries stage and Deliver output prefs on move without clobbering existing destination values", () => {
    writeLastStage(SRC, "deliver");
    writeDeliverOutput(SRC, "chapters");

    carryStagePrefs(SRC, DST);
    expect(readLastStage(DST)).toBe("deliver");
    expect(readDeliverOutput(DST)).toBe("chapters");

    // Existing destination preference wins over a newer carry.
    writeLastStage(SRC, "review");
    writeDeliverOutput(SRC, "clips");
    writeLastStage(DST, "edit");
    carryStagePrefs(SRC, DST);
    expect(readLastStage(DST)).toBe("edit");
    expect(readDeliverOutput(DST)).toBe("chapters");
  });

  it("ignores share keys on move and remove", () => {
    writeLastStage("share:tok123", "deliver");
    writeDeliverOutput("share:tok123", "listen");
    expect(readLastStage("share:tok123")).toBeNull();
    expect(readDeliverOutput("share:tok123")).toBeNull();

    carryStagePrefs("share:tok123", DST);
    expect(readLastStage(DST)).toBeNull();
    expect(readDeliverOutput(DST)).toBeNull();

    removeStagePrefs("share:tok123");
  });

  it("removes both stage and Deliver output prefs without touching other projects", () => {
    writeLastStage(SRC, "deliver");
    writeDeliverOutput(SRC, "feed");
    writeLastStage(DST, "prepare");
    writeDeliverOutput(DST, "listen");

    removeStagePrefs(SRC);
    expect(readLastStage(SRC)).toBeNull();
    expect(readDeliverOutput(SRC)).toBeNull();
    expect(readLastStage(DST)).toBe("prepare");
    expect(readDeliverOutput(DST)).toBe("listen");
  });
});

describe("dismissed missing video", () => {
  const seen = { s1: { failed: 60 } };

  it("is kept per project and follows a moved one", () => {
    writeVideoLossSeen(SRC, seen);
    expect(readVideoLossSeen(SRC)).toEqual(seen);
    expect(readVideoLossSeen(DST)).toEqual({});
    carryStagePrefs(SRC, DST);
    expect(readVideoLossSeen(DST)).toEqual(seen);
    removeStagePrefs(SRC);
    expect(readVideoLossSeen(SRC)).toEqual({});
  });

  it("is held for the tab when storage refuses it", () => {
    const refuse = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("quota");
      });
    writeVideoLossSeen("/refused.sharecut", seen);
    expect(readVideoLossSeen("/refused.sharecut")).toEqual(seen);
    refuse.mockRestore();
  });

  it("reads anything else in the key as nothing seen", () => {
    localStorage.setItem(`sharecut.videoLossSeen:${SRC}`, "[1");
    expect(readVideoLossSeen(SRC)).toEqual({});
  });
});
