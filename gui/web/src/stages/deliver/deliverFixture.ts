import type { ClipWord } from "./clipTrim";
import type { DeliverFiles } from "./deliverFiles";
import {
  type Chapter,
  type Clip,
  type EpisodeSettings,
  type ExportRequest,
  type ExportState,
  estimateBytes,
  partSeconds,
  type ReadinessFacts,
} from "./deliverLogic";
import type { ExportedFile, FileAccess } from "./exportedFileModel";

export const TOTAL = 3120;

export const CLEAR_FACTS: ReadinessFacts = {
  suggestions: { decided: 14, total: 14 },
  comments: { resolved: 3, total: 3 },
  unsureWordsLeft: 0,
  mixUpToDate: true,
  loudness: "podcast",
  chapters: 5,
  editsSaved: 23.6,
};

export const PENDING_FACTS: ReadinessFacts = {
  ...CLEAR_FACTS,
  suggestions: { decided: 12, total: 14 },
};

export const OPEN_FACTS: ReadinessFacts = {
  ...CLEAR_FACTS,
  comments: { resolved: 2, total: 3 },
  unsureWordsLeft: 2,
};

export const MEASURED_FACTS: ReadinessFacts = {
  ...CLEAR_FACTS,
  measuredLufs: -16.1,
  truePeak: -2.1,
};

export const SETTINGS: EpisodeSettings = {
  formats: ["mp3", "wav"],
  loudness: "podcast",
  part: { mode: "whole" },
};

export const CHAPTERS: readonly Chapter[] = [
  { id: "c1", at: 0, title: "Cold open" },
  { id: "c2", at: 312.4, title: "The old mill" },
  { id: "c3", at: 1180, title: "What the river wanted" },
  { id: "c4", at: 2410.5, title: "Listener mail" },
];

export const CLIPS: readonly Clip[] = [
  {
    id: "k1",
    title: "Nobody asked the river",
    start: 612,
    end: 653,
    score: 0.82,
    approved: false,
  },
  {
    id: "k2",
    title: "The boat was still there",
    start: 1840,
    end: 1868,
    score: 0.55,
    approved: false,
  },
  {
    id: "k3",
    title: "Cold open",
    start: 0,
    end: 33,
    score: 0.31,
    approved: true,
  },
];

export const REQUEST: ExportRequest = {
  settings: SETTINGS,
  clips: [{ id: "k3", start: 0, end: 33, title: "Cold open" }],
  chapters: CHAPTERS,
  range: null,
};

/** The finished export a host would report for a request. */
export function exportedState(
  request: ExportRequest,
  phase: "done" | "stale" = "done",
): Extract<ExportState, { phase: "done" | "stale" }> {
  return {
    phase,
    when: "2 h ago",
    exported: request,
  };
}

const PART_BYTES = { mp3: 11 * 1024 * 1024, wav: 118 * 1024 * 1024 };

const partFiles = (
  number: number,
  range: string,
  current: boolean,
  wavBytes = PART_BYTES.wav,
): ExportedFile[] =>
  (["mp3", "wav"] as const).map((ext) => ({
    id: `Field Notes - Part ${number}.${ext}`,
    name: `Field Notes - Part ${number}.${ext}`,
    kind: "part",
    label: `Part ${number} · ${range}`,
    bytes: ext === "wav" ? wavBytes : PART_BYTES.mp3,
    current,
  }));

/** Two Parts as the server lists them: the first is stale, the second has a wav over 200 MB. */
export const PART_FILES: readonly ExportedFile[] = [
  ...partFiles(1, "12:00–24:30", false),
  ...partFiles(2, "31:10–58:45", true, 312 * 1024 * 1024),
];

export function exportedFilesOf(
  request: ExportRequest,
  access: FileAccess = "download",
): DeliverFiles {
  const seconds = partSeconds(request.settings.part, TOTAL);
  const audio = request.settings.formats.map((id) => ({
    id: `field-notes.${id}`,
    name: `field-notes.${id}`,
    kind: "audio" as const,
    label: id === "wav" ? "Lossless master" : "Listening file",
    bytes: estimateBytes(id, seconds),
    current: true,
  }));
  const clips = request.clips.map((clip) => ({
    id: `clips/${clip.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.wav`,
    name: `${clip.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.wav`,
    kind: "audio" as const,
    label: "Clip",
    bytes: estimateBytes("wav", clip.end - clip.start),
    current: true,
  }));
  const files = [...audio, ...clips];
  return {
    access,
    files: files.map((file) => ({
      ...file,
      href: access === "download" ? `#${file.id}` : undefined,
    })),
    archive:
      access === "download"
        ? {
            name: "field-notes-export.zip",
            count: files.length,
            bytes: files.reduce((sum, file) => sum + file.bytes, 0),
            href: "#archive",
          }
        : null,
  };
}

export const NEVER: ExportState = { phase: "never" };
export const RUNNING: ExportState = {
  phase: "running",
  progress: 0.6,
  detail: "Mastering · Writing MP3 · 60%",
};
export const DONE = exportedState(REQUEST);
export const STALE = exportedState(REQUEST, "stale");
export const NEEDS_MODEL: ExportState = {
  phase: "needs-model",
  model: {
    id: "whisper",
    variant: "large-v3-turbo",
    label: "Whisper speech model",
    purpose: "transcription",
    size: "~1.6 GB",
    sizeBytes: 1_600_000_000,
    state: "missing",
  },
};
export const FAILED: ExportState = {
  phase: "failed",
  cause: "The disk is full. Free some space and try again.",
};

export const LINK = "https://share.example.app/l/7Hq2mXk9TnP4vLr8Za3w";
export const OPENED_BY = [
  { name: "Rosa", colorIndex: 2 },
  { name: "Jon", colorIndex: 1 },
];

const SAMPLE_TEXT = [
  "So",
  "nobody",
  "asked",
  "the",
  "river",
  "what",
  "it",
  "wanted",
  "and",
  "that",
  "is",
  "the",
  "whole",
  "story",
];

/** Words around the three clips, deterministic: a word every 0.45 to 0.7 s with short gaps. */
export const WORDS: readonly ClipWord[] = (() => {
  const words: ClipWord[] = [];
  for (const [from, to] of [
    [0, 40],
    [606, 660],
    [1834, 1874],
  ] as const) {
    let t = from;
    let i = 0;
    while (t < to) {
      const length = 0.3 + ((i * 7) % 5) * 0.08;
      words.push({
        text: SAMPLE_TEXT[i % SAMPLE_TEXT.length] as string,
        start: Number(t.toFixed(2)),
        end: Number((t + length).toFixed(2)),
      });
      t += length + 0.1 + ((i * 3) % 4) * 0.05;
      i += 1;
    }
  }
  return words;
})();

/** Two peaks a second over the whole episode, deterministic. */
export const PEAKS: readonly number[] = Array.from(
  { length: TOTAL * 2 },
  (_, i) =>
    Number(
      Math.min(
        1,
        0.15 + Math.abs(Math.sin(i * 0.37)) * 0.55 + ((i * 13) % 7) * 0.04,
      ).toFixed(2),
    ),
);
