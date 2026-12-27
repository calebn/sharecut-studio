import { describe, expect, it } from "vitest";
import type { VideoFolderPersonResponse } from "../api";
import { videoFolderDiscoveryResult } from "../test/videoIngestFixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  buildCandidateGroups,
  everyoneLine,
  filesInShow,
  folderCameras,
  framingBadgeLabel,
  mediaSummary,
  scanSummary,
} from "./videoIngestLabels";

function person(
  name: string,
  track: string | null,
  recordings: readonly (readonly string[])[],
): VideoFolderPersonResponse {
  return {
    speaker_label: name,
    audio_paths: [],
    video_paths: recordings.flat(),
    chapter_groups: recordings.map((files) => ({
      group_key: files.join(),
      camera_family: "single",
      file_paths: [...files],
      file_sizes: files.map(() => 10),
    })),
    suggested_track_id: track,
  };
}

const holds = (...files: readonly (readonly [string, number])[]) => [
  videoCamera({
    media: files.map(([label, size_bytes]) =>
      videoCameraMedia({ label, size_bytes }),
    ),
  }),
];

const tracks = [
  { id: "t1", label: "Ann", speaker: "Ann" },
  { id: "t2", label: "Bob", speaker: "Bob" },
];

describe("a camera file", () => {
  it("names its place and size in plain words, with no codec or storage mode", () => {
    const summary = (outside_project: boolean) =>
      mediaSummary(
        videoCameraMedia({ storage_mode: "reference", outside_project }),
      );
    expect(summary(false)).toBe("cameras/cam-a.mp4 · 1920x1080");
    expect(summary(true)).toBe(
      "cameras/cam-a.mp4 · 1920x1080 · outside the project",
    );
  });
});

describe("how a camera sits in each shape", () => {
  it("names the shapes that show the whole picture", () => {
    const box = (aspect: "16:9" | "9:16" | "1:1", zoom = 1, whole = false) => ({
      aspect,
      cx: 0.5,
      cy: 0.5,
      zoom,
      whole,
    });
    expect(
      framingBadgeLabel([box("16:9", 1, true), box("9:16", 1.4), box("1:1")]),
    ).toBe("16:9 whole, 9:16 1.40x, 1:1");
    expect(framingBadgeLabel([])).toBeNull();
  });
});

describe("a scanned folder", () => {
  it("says what was read, what matches nobody and what was left out", () => {
    const { people } = videoFolderDiscoveryResult();
    const said = (scanned_files: number, rest: string[], truncated: boolean) =>
      scanSummary(
        videoFolderDiscoveryResult({
          people,
          scanned_files,
          unmatched_paths: rest,
          truncated,
        }),
      );
    expect(said(1, [], false)).toBe("Scanned 1 file (1 speaker).");
    expect(said(500, ["a", "b", "c"], true)).toBe(
      "Scanned 500 files (1 speaker). 3 files don't match anyone. Only part of this folder was read. Choose a smaller one.",
    );
  });

  it("lists the files of a recording without the kind of camera", () => {
    const ann = person("Ann", "t1", [["a1.mp4", "a2.mp4"]]);
    expect(buildCandidateGroups(ann, filesInShow([]))[0]?.label).toBe(
      "a1.mp4, a2.mp4",
    );
  });

  it("knows a file of the show by its name and size, in any folder", () => {
    const inShow = filesInShow(holds(["a.mp4", 10]));
    expect(inShow("/exports/zoom/a.mp4", 10)).toBe(true);
    expect(inShow("C:\\exports\\a.mp4", 10)).toBe(true);
    expect(inShow("/exports/zoom/a.mp4", 11)).toBe(false);
    expect(inShow("/exports/zoom/b.mp4", 10)).toBe(false);
  });

  it("calls a recording in the show once all its chapters are", () => {
    const ann = person("Ann", "t1", [["a1.mp4", "a2.mp4"]]);
    const seen = (cameras: ReturnType<typeof holds>) =>
      buildCandidateGroups(ann, filesInShow(cameras)).map((g) => g.inShow);
    expect(seen(holds(["a1.mp4", 10]))).toEqual([false]);
    expect(seen(holds(["a1.mp4", 10], ["a2.mp4", 10]))).toEqual([true]);
  });

  it("offers several recordings as one camera until one is in the show", () => {
    const cy = person("Cy", "t1", [["c1.mp4"], ["c2.mp4"]]);
    const keys = (cameras: ReturnType<typeof holds>) =>
      buildCandidateGroups(cy, filesInShow(cameras)).map((g) => g.key);
    expect(keys([])).toHaveLength(3);
    expect(keys([])).toContain("all");
    expect(keys(holds(["c1.mp4", 10]))).toHaveLength(2);
  });

  it("takes only people with one new recording and a track of their own", () => {
    const names = (
      people: readonly VideoFolderPersonResponse[],
      cameras: ReturnType<typeof holds> = [],
    ) => folderCameras(people, cameras, tracks).map((row) => row.label);
    const ann = person("Ann", "t1", [["a.mp4"]]);
    const bob = person("Bob", "t2", [["b.mp4"]]);
    expect(names([ann, bob])).toEqual(["Ann", "Bob"]);
    expect(names([ann, bob], holds(["a.mp4", 10]))).toEqual(["Bob"]);
    expect(names([ann, person("Gone", "t9", [["g.mp4"]])])).toEqual(["Ann"]);

    // The host's camera matches Ann's track by its label. Nobody can tell whose it is, also
    // once Ann's is in the show or has two recordings.
    const host = person("Host", "t1", [["h.mp4"]]);
    expect(names([ann, host, bob])).toEqual(["Bob"]);
    expect(names([ann, host, bob], holds(["a.mp4", 10]))).toEqual(["Bob"]);
    const annTwice = person("Ann", "t1", [["a.mp4"], ["a2.mp4"]]);
    expect(names([annTwice, host, bob])).toEqual(["Bob"]);
    // A person with sound alone takes no track away.
    expect(names([ann, person("Ann audio", "t1", [])])).toEqual(["Ann"]);
  });

  it("makes new people of those without a track, unless the scan says why not", () => {
    const ann = person("Ann", "t1", [["a.mp4"]]);
    const cy = person("Cy", null, [["c.mp4"]]);
    const bob = {
      ...person("bob", null, [["b.mp4"]]),
      new_person_refusal: "The show has this name already.",
    };
    const found = folderCameras([ann, cy, bob], [], tracks);
    expect(found.map((row) => [row.label, row.followsTrackId])).toEqual([
      ["Ann", "t1"],
      ["Cy", null],
    ]);
    expect(everyoneLine(found)).toBe(
      "Ann: one camera each, following their own track. New in the show, with the sound of their files: Cy.",
    );
  });
});
