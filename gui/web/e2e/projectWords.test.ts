import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  activeWordText,
  clearTranscripts,
  countWords,
  replaceWords,
  type StoredProject,
  setWordConfidence,
  setWordText,
} from "./projectWords";

function workspace(): { dir: string; project: StoredProject; file: string } {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "project-words-"));
  const project: StoredProject = {
    transcripts: {
      per_track: [
        {
          track_id: "host",
          words_ref: { sha256: "0".repeat(64), count: 0 },
          archived: [],
        },
      ],
      combined: null,
    },
  };
  replaceWords(
    project,
    dir,
    "host",
    ["a", "b", "c", "d"].map((text, i) => ({ text, start: i, end: i + 0.5 })),
  );
  const file = path.join(dir, "episode.sharecut");
  fs.writeFileSync(file, JSON.stringify(project));
  return { dir, project, file };
}

describe("projectWords", () => {
  it("reads active words around cut slots", () => {
    const { project, file } = workspace();
    project.transcripts.per_track[0].archived = [[1, 1, 1]];
    fs.writeFileSync(file, JSON.stringify(project));
    expect(activeWordText(file, "host", 0)).toBe("a");
    expect(activeWordText(file, "host", 1)).toBe("c");
  });

  it("sets a confidence by active index and names a new object", () => {
    const { dir, project } = workspace();
    const before = project.transcripts.per_track[0].words_ref.sha256;
    setWordConfidence(project, dir, "host", [2], 0.4);
    const after = project.transcripts.per_track[0].words_ref;
    expect(after.sha256).not.toBe(before);
    expect(fs.existsSync(path.join(dir, "objects", after.sha256))).toBe(true);
    expect(countWords(project)).toBe(4);
  });

  it("rewrites the text of an active word past a cut one", () => {
    const { dir, project, file } = workspace();
    project.transcripts.per_track[0].archived = [[1, 1, 1]];
    setWordText(project, dir, "host", [1], "z");
    fs.writeFileSync(file, JSON.stringify(project));
    expect(activeWordText(file, "host", 0)).toBe("a");
    expect(activeWordText(file, "host", 1)).toBe("z");
  });

  it("clears every track and the combined transcript", () => {
    const { dir, project } = workspace();
    project.transcripts.combined = { sha256: "1".repeat(64), count: 3 };
    clearTranscripts(project, dir);
    expect(countWords(project)).toBe(0);
    expect(project.transcripts.combined?.count).toBe(0);
  });
});
