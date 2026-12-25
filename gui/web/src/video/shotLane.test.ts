import { describe, expect, it } from "vitest";
import { programShot, programView } from "../test/programFixtures";
import { cutTimeline } from "../test/videoMonitorFixtures";
import {
  layoutShotLane,
  MIN_SHOT_PX,
  MIN_TOUCH_SHOT_PX,
  pictureHoles,
  type ShotBlock,
  shotBlocks,
  shotThumbs,
} from "./shotLane";

const camOf = (blocks: readonly ShotBlock[]) =>
  blocks.map(({ start, end, cam, shot }) => [start, end, cam, shot?.id]);

const lay = (
  blocks: readonly ShotBlock[],
  pxPerSec: number,
  extra: Partial<Parameters<typeof layoutShotLane>[0]> = {},
) =>
  layoutShotLane({
    blocks,
    pxPerSec,
    fromPx: 0,
    toPx: 10_000,
    minPx: MIN_SHOT_PX,
    keepId: null,
    ...extra,
  });

describe("shotBlocks", () => {
  it("fills the show between the shots with the camera the show has there", () => {
    const program = programView({
      shots: [
        programShot("b", 20, 30, "camB"),
        programShot("a", 5, 10, "camA"),
      ],
    });
    expect(camOf(shotBlocks(program, 40))).toEqual([
      [0, 5, "camA", undefined],
      [5, 10, "camA", "a"],
      [10, 20, "camB", undefined],
      [20, 30, "camB", "b"],
      [30, 40, "camA", undefined],
    ]);
  });

  it("is one block where no shot was made", () => {
    expect(camOf(shotBlocks(programView(), 12))).toEqual([
      [0, 12, "camA", undefined],
    ]);
    expect(shotBlocks(programView(), 0)).toEqual([]);
  });
});

describe("layoutShotLane", () => {
  const dense = shotBlocks(
    programView({
      shots: [
        programShot("long", 0, 10, "camA"),
        programShot("s1", 10, 10.5, "camB"),
        programShot("s2", 10.5, 11, "camA"),
        programShot("s3", 11, 11.5, "camB"),
        programShot("end", 11.5, 20, "camA"),
      ],
    }),
    20,
  );

  it("draws switches that are too close together as one stretch", () => {
    const { shots, stretches } = lay(dense, 4);
    expect(shots.map(({ shot }) => shot?.id)).toEqual(["long", "end"]);
    expect(stretches).toEqual([{ leftPx: 40, widthPx: 6 }]);
  });

  it("draws no shot that is too narrow for a finger", () => {
    const { shots } = lay(dense, 20, { minPx: MIN_TOUCH_SHOT_PX });
    expect(shots.map(({ shot }) => shot?.id)).toEqual(["long", "end"]);
  });

  it("keeps the selected shot by itself among them", () => {
    const { shots, stretches } = lay(dense, 4, { keepId: "s2" });
    expect(shots.map(({ shot }) => shot?.id)).toEqual(["long", "s2", "end"]);
    expect(stretches).toEqual([
      { leftPx: 40, widthPx: 2 },
      { leftPx: 44, widthPx: 2 },
    ]);
  });

  it("leaves out what is far off the screen", () => {
    const { shots } = lay(dense, 100, { fromPx: 1100, toPx: 1140 });
    expect(shots.map(({ shot }) => shot?.id)).toEqual(["s2", "s3"]);
  });

  it("keeps the selected shot off the screen too, so its bar can point at it", () => {
    const { shots } = lay(dense, 100, {
      fromPx: 1100,
      toPx: 1140,
      keepId: "end",
    });
    expect(shots.map(({ shot }) => shot?.id)).toEqual(["s2", "s3", "end"]);
  });
});

describe("shotThumbs", () => {
  const thumbs = (
    pxPerSec: number,
    extra: Partial<Parameters<typeof shotThumbs>[0]> = {},
    end = 30,
  ) =>
    shotThumbs({
      shots: lay(
        shotBlocks(
          programView({ shots: [programShot("a", 0, end, "camA")] }),
          end,
        ),
        pxPerSec,
      ).shots,
      pxPerSec,
      fromPx: 0,
      toPx: 10_000,
      viewPx: 800,
      heightPx: 45,
      timelines: { camA: cutTimeline() },
      picture: null,
      sheetUrlOf: (fp, sheet) => `/${fp}/${String(sheet)}`,
      ...extra,
    });

  it("shows the file frame of the moment under each picture, past a cut and in the next file", () => {
    // 80 px a picture, so 4 s each: 2 s, 6 s, 10 s (after the cut), 14 s, none in the hole, 22 s, 26 s.
    const row = thumbs(20);
    expect(row.map(({ leftPx, sheetUrl }) => [leftPx, sheetUrl])).toEqual([
      [0, "/fp-cam-a/0"],
      [80, "/fp-cam-a/0"],
      [160, "/fp-cam-a/0"],
      [240, "/fp-cam-a/0"],
      [400, "/fp-cam-a-2/0"],
      [480, "/fp-cam-a-2/0"],
      [560, "/fp-cam-a-2/0"],
    ]);
    // File second 5 is the third frame; file second 43 is the 22nd, on the third line of the sheet.
    expect(row[0]).toMatchObject({ sheetXPx: -160, sheetYPx: -0 });
    expect(row[2]).toMatchObject({ sheetXPx: -80, sheetYPx: -90 });
  });

  it("has no pictures at a zoom that puts many sheets on screen, wherever the show is", () => {
    const timelines = Object.fromEntries(
      ["camA", "camB", "camC"].map((cam) => [
        cam,
        cutTimeline({ files: [cam], spans: [[0, 3600, 0, 0, 1]] }),
      ]),
    );
    const at = (pxPerSec: number, fromPx: number) =>
      thumbs(pxPerSec, { timelines, fromPx, viewPx: 1400 }, 3600).length;
    expect(at(2, 0)).toBeGreaterThan(0);
    expect(at(2, 4000)).toBeGreaterThan(0);
    expect(at(0.9, 0)).toBe(0);
    expect(at(0.9, 2000)).toBe(0);
  });

  it("crops the last picture of a shot to its middle", () => {
    const last = thumbs(20, {}, 6)[1];
    expect(last).toMatchObject({ leftPx: 80, widthPx: 40 });
    // 5 s into the show is file second 8, the fifth frame, 20 px in.
    expect(last?.sheetXPx).toBe(-4 * 80 - 20);
  });

  it("follows the camera that is really on screen", () => {
    const row = thumbs(20, {
      timelines: {
        camA: cutTimeline(),
        camB: cutTimeline({ camera_id: "camB", files: ["fp-b", "fp-b-2"] }),
      },
      picture: [
        [0, 4, "camB", []],
        [4, 30, null, []],
      ],
    });
    expect(row.map(({ sheetUrl }) => sheetUrl)).toEqual(["/fp-b/0"]);
  });

  it("draws nothing where the filmstrip is not there yet, or in a sliver", () => {
    expect(thumbs(20, { sheetUrlOf: () => null })).toEqual([]);
    expect(thumbs(20, { timelines: null })).toEqual([]);
    expect(thumbs(20, {}, 0.5)).toEqual([]);
  });

  it("starts at the first picture that reaches the screen", () => {
    const row = thumbs(20, { fromPx: 170, toPx: 250 });
    expect(row.map(({ leftPx }) => leftPx)).toEqual([160, 240]);
  });
});

it("finds the stretches without a picture", () => {
  expect(
    pictureHoles([
      [0, 4, "camA", []],
      [4, 9, null, []],
    ]),
  ).toEqual([{ start: 4, end: 9 }]);
  expect(pictureHoles(null)).toEqual([]);
});
