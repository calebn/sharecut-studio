import { describe, expect, it } from "vitest";
import type { VideoFolderPersonResponse } from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  buildCandidateGroups,
  filesInShow,
  folderCameras,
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

describe("a scanned folder", () => {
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
});
