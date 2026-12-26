import { describe, expect, it } from "vitest";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { cameraFileName, cameraName, fileOfCamera } from "./cameraNames";

describe("camera names", () => {
  it("tells cameras without a label of their own apart by number, never by id", () => {
    const cameras = ["Ann", " ", "Ann", "Wide"].map((label, index) =>
      videoCamera({ camera_id: `cam${index}`, label }),
    );
    expect(cameras.map((camera) => cameraName(camera, cameras))).toEqual([
      "Ann (camera 1)",
      "Camera 2",
      "Ann (camera 3)",
      "Wide",
    ]);
  });

  it("calls a file by its name, or by its number in the camera", () => {
    const media = [
      videoCameraMedia({ media_id: "m1", label: "ann.mov" }),
      videoCameraMedia({ media_id: "m2", label: null }),
    ];
    const camera = videoCamera({ media });
    expect(media.map((file) => cameraFileName(camera, file))).toEqual([
      "ann.mov",
      "File 2",
    ]);
  });

  it("says whose a file is, by the name the camera has everywhere", () => {
    const media = videoCameraMedia({ label: "Part 1" });
    const cameras = ["Ann", "Ann", "Ben"].map((label, index) =>
      videoCamera({ camera_id: `cam${index}`, label, media: [media] }),
    );
    expect(cameras.map((row) => fileOfCamera(row, media, cameras))).toEqual([
      "Part 1 of Ann (camera 1)",
      "Part 1 of Ann (camera 2)",
      "Part 1 of Ben",
    ]);
  });
});
