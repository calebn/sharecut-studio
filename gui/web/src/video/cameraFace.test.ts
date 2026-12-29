import { describe, expect, it } from "vitest";
import { programCamera, programView } from "../test/programFixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { faceBackground, faceCrop } from "./cameraFace";

const FRAME = { quickFp: "fp", sheetUrl: "/sheet.jpg", col: 3, row: 2 };
const WHOLE = { x: 0, y: 0, w: 1, h: 1 };

/** The part of the sheet on screen, in frames, that the CSS percentages come to. */
function shownPart(crop: typeof WHOLE) {
  const { backgroundSize, backgroundPosition } = faceBackground(FRAME, crop);
  const [size = [], at = []] = [backgroundSize, backgroundPosition].map(
    (pair) => pair.split(" ").map((share) => Number.parseFloat(share) / 100),
  );
  return [0, 1].map((axis) => {
    const span = 10 / (size[axis] ?? 0);
    const from = (at[axis] ?? 0) * (10 - span);
    return [Number(from.toFixed(2)), Number(span.toFixed(2))];
  });
}

describe("faceBackground", () => {
  it("fills the button with one frame, or with a part of it", () => {
    expect(shownPart(WHOLE)).toEqual([
      [3, 1],
      [2, 1],
    ]);
    expect(shownPart({ x: 0.5, y: 0.25, w: 0.5, h: 0.5 })).toEqual([
      [3.5, 0.5],
      [2.25, 0.5],
    ]);
  });
});

describe("faceCrop", () => {
  const camera = (width: number, height: number) =>
    videoCamera({ media: [videoCameraMedia({ width, height })] });
  const program = (framing: ReturnType<typeof programCamera>["framing"]) =>
    programView({ cameras: [programCamera("cam-a", { framing })] });

  it("shows all of a wide picture, and the middle of an upright one without stretching it", () => {
    expect(faceCrop(program([]), camera(1920, 1080), "fp-cam-a")).toEqual(
      WHOLE,
    );
    const { x, y, w, h } = faceCrop(
      program([]),
      camera(1080, 1920),
      "fp-cam-a",
    );
    expect([x, w]).toEqual([0, 1]);
    expect(y + h / 2).toBeCloseTo(0.5);
    // As wide as 1080 pixels, so 607.5 of the 1920 down.
    expect(h).toBeCloseTo(607.5 / 1920);
  });

  it("uses the camera's crop, also under Show all of it", () => {
    const crop = {
      aspect: "16:9",
      cx: 0.75,
      cy: 0.25,
      zoom: 2,
      whole: false,
    } as const;
    const shown = { x: 0.5, y: 0, w: 0.5, h: 0.5 };
    expect(faceCrop(program([crop]), camera(1920, 1080), "fp-cam-a")).toEqual(
      shown,
    );
    expect(
      faceCrop(
        program([{ ...crop, whole: true }]),
        camera(1920, 1080),
        "fp-cam-a",
      ),
    ).toEqual(shown);
  });
});
