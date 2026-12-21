import { describe, expect, it } from "vitest";
import { programShot, programView } from "../test/programFixtures";
import {
  allReviewedText,
  directorShotIds,
  firstReviewId,
  nextAfterId,
  reviewPosition,
  stepReviewId,
} from "./programReview";

const shots = (overrides: Record<string, object> = {}) =>
  programView({
    mode: "auto",
    shots: ["a", "b", "c", "d"].map((id, at) =>
      programShot(id, at * 5, at * 5 + 5, "camA", overrides[id]),
    ),
  });

describe("review order", () => {
  it("steps by start time from a shot that left the unreviewed list after a re-angle", () => {
    const video = shots({ c: { source: "pinned" } });
    expect(stepReviewId(video, "c", "next")).toBe("d");
    expect(stepReviewId(video, "c", "prev")).toBe("b");
  });

  it("steps on from a shot marked reviewed elsewhere", () => {
    const video = shots({ c: { reviewed: true } });
    expect(stepReviewId(video, "c", "next")).toBe("d");
  });

  it("stops at either end of the show", () => {
    const video = shots();
    expect(stepReviewId(video, "a", "prev")).toBeNull();
    expect(stepReviewId(video, "d", "next")).toBeNull();
  });

  it("steps from the playhead when the shot is gone", () => {
    expect(stepReviewId(shots(), "gone", "next", 7)).toBe("c");
    expect(stepReviewId(shots(), "gone", "prev", 7)).toBe("b");
  });

  it("numbers a switch by its place among the show's switches, not among the unreviewed", () => {
    const video = shots({ a: { reviewed: true }, b: { reviewed: true } });
    expect(reviewPosition(video, "c")).toEqual({ index: 2, total: 4 });
  });

  it("keeps counting a re-angled shot while it is the one under review", () => {
    const video = shots({ c: { source: "pinned" } });
    expect(reviewPosition(video, "c")).toEqual({ index: 2, total: 4 });
  });

  it("keeps the numbering after a re-angle by the switches review started with", () => {
    const video = shots({ c: { source: "pinned" } });
    const roster = directorShotIds(shots());
    expect(roster).toEqual(["a", "b", "c", "d"]);
    expect(reviewPosition(video, "d", roster)).toEqual({ index: 3, total: 4 });
  });

  it("wraps to the earliest unreviewed switch after the last is marked", () => {
    const video = shots({ b: { reviewed: true }, c: { reviewed: true } });
    expect(nextAfterId(video, "d")).toEqual({ id: "a", wrapped: true });
    expect(nextAfterId(video, "a")).toEqual({ id: "d", wrapped: false });
  });

  it("finds nothing once the marked shot was the last one left", () => {
    const video = shots({
      a: { reviewed: true },
      b: { reviewed: true },
      c: { reviewed: true },
    });
    expect(nextAfterId(video, "d")).toEqual({ id: null, wrapped: false });
    expect(allReviewedText(4)).toBe("All 4 switches reviewed");
    expect(firstReviewId(video, 0)).toBe("d");
  });
});
