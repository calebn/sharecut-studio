import { describe, expect, it } from "vitest";
import type { ShowPictureRow } from "../api";
import { programCamera, programShot } from "../test/programFixtures";
import {
  cutTimeline,
  showTimelines,
  timelineWithPicture,
} from "../test/videoMonitorFixtures";
import { mostCamerasShown, shownPictureAt } from "./shownPicture";

const PROGRAM = {
  cameras: [
    programCamera("cam-a"),
    programCamera("cam-b"),
    programCamera("cam-c", { wide: true }),
  ],
  shots: [
    programShot("one", 0, 5, "cam-a"),
    programShot("two", 5, 10, "cam-a"),
    programShot("three", 10, 20, "cam-b", { also: ["cam-c"], layout: 2 }),
  ],
};
const PICTURE: readonly ShowPictureRow[] = [
  [0, 10, "cam-a", []],
  [10, 18, "cam-b", ["cam-c"]],
  [18, 19, null, []],
  [19, 20, "cam-c", []],
];
/** `cam-b` is away from 6 to 8, `cam-a` from 7 to 9, and `cam-d` has no sync. */
const spans = (...rows: readonly (readonly [number, number])[]) =>
  timelineWithPicture("fp", ...rows);
const SHOW = showTimelines(
  {
    "cam-a": spans([0, 7], [9, 20]),
    "cam-b": spans([0, 6], [8, 20]),
    "cam-c": spans([0, 20]),
    "cam-d": cutTimeline({ synced: false, spans: [] }),
  },
  PICTURE,
  [
    [6, 9, "cam-c"],
    [15, 16, null],
  ],
);
const at = (showSec: number, show: typeof SHOW | null = SHOW) =>
  shownPictureAt(PROGRAM, show, null, showSec);
const liveAt = (showSec: number, ...[cam = "", ...also]: string[]) =>
  shownPictureAt(PROGRAM, SHOW, { cam, also }, showSec).cameras;

describe("shownPictureAt", () => {
  it.each([
    [0, ["cam-a"], "one"],
    [5, ["cam-a"], "two"],
    [10, ["cam-b", "cam-c"], "three"],
    [18.5, [], "three"],
    [19, ["cam-c"], "three"],
    // The last picture and its shot hold a little past the end of the show.
    [20, ["cam-c"], "three"],
    [20.15, ["cam-c"], "three"],
    [20.3, [], "three"],
  ])("shows the row at %s", (showSec, cameras, shotId) => {
    expect(at(showSec)).toMatchObject({ cameras, shotId });
  });

  it("names the cameras of the next cut to load", () => {
    expect(at(1).near).toEqual(["cam-a", "cam-b", "cam-c"]);
    expect(at(18.5).near).toEqual(["cam-c"]);
    expect(at(19.5).near).toEqual(["cam-c"]);
  });

  it("shows a live pin at once and keeps the show's cameras loaded", () => {
    const live = { cam: "cam-c", also: ["cam-a"] };
    expect(shownPictureAt(PROGRAM, SHOW, live, 1)).toEqual({
      cameras: ["cam-c", "cam-a"],
      near: ["cam-a", "cam-b", "cam-c", "cam-c", "cam-a"],
      shotId: null,
    });
    // Before the host has said where each camera has a picture.
    expect(shownPictureAt(PROGRAM, null, live, 1).cameras).toEqual([
      "cam-c",
      "cam-a",
    ]);
  });

  it.each([
    [5.9, ["cam-a", "cam-b", "cam-c"]],
    [6, ["cam-a", "cam-c"]],
    [7, ["cam-c"]],
    [8, ["cam-b", "cam-c"]],
    [9, ["cam-a", "cam-b", "cam-c"]],
    // As the saved shot, it holds a little past the end of the show.
    [20.15, ["cam-a", "cam-b", "cam-c"]],
    [20.3, []],
  ])("closes a live grid up to who has a picture at %s", (showSec, cameras) => {
    expect(liveAt(showSec, "cam-a", "cam-b", "cam-c")).toEqual(cameras);
  });

  it("shows the host's stand-in for a live pin without any picture", () => {
    expect(liveAt(7.5, "cam-b", "cam-a")).toEqual(["cam-c"]);
    expect(liveAt(6.5, "cam-b")).toEqual(["cam-c"]);
    expect(liveAt(15.5, "cam-d")).toEqual([]);
  });

  it("keeps the cameras of a live pin loaded while they are away", () => {
    const live = { cam: "cam-b", also: ["cam-a"] };
    const { near } = shownPictureAt(PROGRAM, SHOW, live, 7.5);
    expect(near).toEqual(expect.arrayContaining(["cam-a", "cam-b"]));
  });

  it("shows the Program's one camera until the rows are in", () => {
    expect(at(12, null)).toEqual({
      cameras: ["cam-b"],
      near: [],
      shotId: "three",
    });
    const unsynced = { cameras: [], shots: [] };
    expect(shownPictureAt(unsynced, null, null, 0).cameras).toEqual([]);
  });
});

it("counts the most cameras on screen at once", () => {
  expect(mostCamerasShown(PICTURE)).toBe(2);
  expect(mostCamerasShown([[0, 5, null, []]])).toBe(1);
  expect(mostCamerasShown(null)).toBe(1);
});
