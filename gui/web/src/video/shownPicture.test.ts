import { describe, expect, it } from "vitest";
import type { ShowPictureRow } from "../api";
import { programCamera, programShot } from "../test/programFixtures";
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
const at = (showSec: number, picture: typeof PICTURE | null = PICTURE) =>
  shownPictureAt(PROGRAM, picture, null, showSec);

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
    expect(shownPictureAt(PROGRAM, PICTURE, live, 1)).toEqual({
      cameras: ["cam-c", "cam-a"],
      near: ["cam-a", "cam-b", "cam-c"],
      shotId: null,
    });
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
