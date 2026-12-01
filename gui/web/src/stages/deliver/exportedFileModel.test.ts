import { describe, expect, it } from "vitest";
import {
  type ExportedFile,
  groupByKind,
  groupParts,
} from "./exportedFileModel";

const file = (
  id: string,
  kind: ExportedFile["kind"],
  label = "Label",
): ExportedFile => ({
  id,
  name: id.split("/").pop() ?? id,
  kind,
  label,
  bytes: 10,
  current: true,
});

describe("groupByKind", () => {
  it("groups by kind in a fixed order and keeps the server order inside a kind", () => {
    const groups = groupByKind([
      file("a.srt", "transcript"),
      file("b.wav", "audio"),
      file("a.mp3", "audio"),
    ]);

    expect(groups.map((g) => [g.title, g.files.map((f) => f.id)])).toEqual([
      ["Audio", ["b.wav", "a.mp3"]],
      ["Transcript", ["a.srt"]],
    ]);
  });

  it("lists selection exports in their own group after the episode files", () => {
    const groups = groupByKind([
      file("bounces/range.wav", "bounce", "Unmastered export"),
      file("show.wav", "audio"),
    ]);

    expect(groups.map((g) => [g.title, g.files.map((f) => f.id)])).toEqual([
      ["Audio", ["show.wav"]],
      ["Exports of a selection", ["bounces/range.wav"]],
    ]);
  });
});

describe("groupParts", () => {
  it("buckets Part files by label in the order the server sent them", () => {
    const groups = groupParts([
      file("show.wav", "audio"),
      file("P2.mp3", "part", "Part 2 · 1:00–2:00"),
      file("P1.mp3", "part", "Part 1 · 0:00–1:00"),
      file("P2.wav", "part", "Part 2 · 1:00–2:00"),
    ]);

    expect(groups.map((g) => [g.label, g.files.map((f) => f.id)])).toEqual([
      ["Part 2 · 1:00–2:00", ["P2.mp3", "P2.wav"]],
      ["Part 1 · 0:00–1:00", ["P1.mp3"]],
    ]);
  });

  it("is empty without Parts, and groupByKind still leaves Parts out", () => {
    const files = [file("P1.mp3", "part", "Part 1")];
    expect(groupParts([file("show.wav", "audio")])).toEqual([]);
    expect(groupByKind(files)).toEqual([]);
  });
});
