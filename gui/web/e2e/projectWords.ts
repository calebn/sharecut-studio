import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";

/**
 * Words in a saved project live in `objects/<sha256>` (zlib, `words/1` columns); the
 * project file holds `words_ref` and `archived` runs (format 2.30). These helpers edit
 * a fixture's words the way the app stores them. Python `podcast episode cat` prints
 * a readable copy when you only need to look.
 */

type Ref = { sha256: string; count: number };
type Blob = {
  format: string;
  count: number;
  text?: string[];
  start?: number[];
  end?: number[];
  confidence?: (number | null)[];
  [column: string]: unknown;
};
type Transcript = {
  track_id: string;
  words_ref: Ref;
  archived: [number, number, number][];
};
export type StoredProject = {
  transcripts: { per_track: Transcript[]; combined: Ref | null };
  [section: string]: unknown;
};
export type WordRow = {
  text: string;
  start: number;
  end: number;
  confidence?: number | null;
};

function objectPath(workspaceDir: string, sha256: string): string {
  return path.join(workspaceDir, "objects", sha256);
}

function readBlob(workspaceDir: string, ref: Ref): Blob {
  const packed = fs.readFileSync(objectPath(workspaceDir, ref.sha256));
  return JSON.parse(zlib.inflateSync(packed).toString("utf8")) as Blob;
}

function writeBlob(workspaceDir: string, blob: Blob): Ref {
  const bytes = Buffer.from(JSON.stringify(blob), "utf8");
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  const file = objectPath(workspaceDir, sha256);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  if (!fs.existsSync(file)) fs.writeFileSync(file, zlib.deflateSync(bytes));
  return { sha256, count: blob.count };
}

function transcriptFor(project: StoredProject, trackId: string): Transcript {
  const found = project.transcripts.per_track.find(
    (track) => track.track_id === trackId,
  );
  if (!found) throw new Error(`No transcript for track ${trackId}`);
  return found;
}

/** Blob slots of the words still active (not cut), in order. */
function activeSlots(transcript: Transcript): number[] {
  const cut = new Set<number>();
  for (const [slot, , length] of transcript.archived)
    for (let i = 0; i < length; i += 1) cut.add(slot + i);
  return Array.from({ length: transcript.words_ref.count }, (_, i) => i).filter(
    (slot) => !cut.has(slot),
  );
}

/** Set one column of active words (by index in the active list) of one track. */
function setWordColumn<T>(
  project: StoredProject,
  workspaceDir: string,
  trackId: string,
  column: "text" | "confidence",
  indices: readonly number[],
  value: T,
): void {
  const transcript = transcriptFor(project, trackId);
  const blob = readBlob(workspaceDir, transcript.words_ref);
  const slots = activeSlots(transcript);
  const values = (blob[column] ?? Array(blob.count).fill(null)) as unknown[];
  for (const index of indices) values[slots[index]] = value;
  transcript.words_ref = writeBlob(workspaceDir, { ...blob, [column]: values });
}

export function setWordConfidence(
  project: StoredProject,
  workspaceDir: string,
  trackId: string,
  indices: readonly number[],
  confidence: number,
): void {
  setWordColumn(
    project,
    workspaceDir,
    trackId,
    "confidence",
    indices,
    confidence,
  );
}

export function setWordText(
  project: StoredProject,
  workspaceDir: string,
  trackId: string,
  indices: readonly number[],
  text: string,
): void {
  setWordColumn(project, workspaceDir, trackId, "text", indices, text);
}

/** Replace every word of one track by `rows` (nothing is cut afterwards). */
export function replaceWords(
  project: StoredProject,
  workspaceDir: string,
  trackId: string,
  rows: readonly WordRow[],
): void {
  const transcript = transcriptFor(project, trackId);
  transcript.words_ref = writeBlob(workspaceDir, {
    format: "words/1",
    count: rows.length,
    text: rows.map((row) => row.text),
    start: rows.map((row) => row.start),
    end: rows.map((row) => row.end),
    confidence: rows.map((row) => row.confidence ?? null),
  });
  transcript.archived = [];
}

/** Remove every word, cut word and combined utterance of a project. */
export function clearTranscripts(
  project: StoredProject,
  workspaceDir: string,
): void {
  for (const transcript of project.transcripts.per_track)
    replaceWords(project, workspaceDir, transcript.track_id, []);
  if (project.transcripts.combined)
    project.transcripts.combined = writeBlob(workspaceDir, {
      format: "combined/1",
      count: 0,
      text: [],
      start: [],
      end: [],
    });
}

/** Total active and cut words across tracks, from the references alone. */
export function countWords(project: StoredProject): number {
  return project.transcripts.per_track.reduce(
    (total, track) => total + track.words_ref.count,
    0,
  );
}

/** The text of one active word of a saved project file. */
export function activeWordText(
  projectPath: string,
  trackId: string,
  index: number,
): string {
  const project = JSON.parse(
    fs.readFileSync(projectPath, "utf8"),
  ) as StoredProject;
  const transcript = transcriptFor(project, trackId);
  const blob = readBlob(path.dirname(projectPath), transcript.words_ref);
  return (blob.text ?? [])[activeSlots(transcript)[index]];
}
