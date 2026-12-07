import type { PersonData } from "./Person";
import { clockText } from "./roomPhase";
import {
  clippedTimes,
  savingFraction,
  savingPercentText,
} from "./roomTileModel";
import type { StatusRowState } from "./StatusRow";

export type TakeLineInput =
  | { kind: "saved" }
  | { kind: "saving"; done: number; total: number }
  | { kind: "saving-indeterminate" }
  | { kind: "offline" }
  | { kind: "land-failed" }
  /** `theirs` is the host reading someone else's line: it names what is missing. */
  | {
      kind: "partly-saved";
      keptSec: number;
      takeSec: number;
      theirs?: true;
    }
  | { kind: "not-recorded"; theirs?: true };

export type TakePersonInput = {
  person: PersonData;
  line: TakeLineInput;
  clipTimes?: string[];
  /** A segment hit the clip-region cap, so later clipping went unrecorded. */
  clipTruncated?: boolean;
};

export type TakeInput = {
  id: string;
  number: number;
  lengthSec: number;
  live?: boolean;
  people: TakePersonInput[];
};

export type TakeLine = {
  key: string;
  name: string;
  state: StatusRowState;
  detail: string;
  progress?: number;
  retry: boolean;
};

export type TakeRow = {
  id: string;
  title: string;
  detail: string;
  state: StatusRowState;
  progress?: number;
  hear: boolean;
  lines: TakeLine[];
};

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

function sentenceCase(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function clipText(entry: TakePersonInput): string | null {
  const times = entry.clipTimes;
  if (!times || times.length === 0) return null;
  const text = `${sentenceCase(clippedTimes(times.length))} · ${times.join(", ")}`;
  return entry.clipTruncated ? `${text} · later clipping not recorded` : text;
}

function clipSummary(people: readonly TakePersonInput[]): string | null {
  const names = people
    .filter((entry) => (entry.clipTimes?.length ?? 0) > 0)
    .map(
      (entry) =>
        `${entry.person.name} ${clippedTimes(entry.clipTimes?.length ?? 0)}`,
    );
  return names.length > 0 ? names.join(", ") : null;
}

function problemSummary(people: readonly TakePersonInput[]): string | null {
  const names = people.flatMap((entry) => {
    const { line } = entry;
    if (line.kind === "not-recorded" && line.theirs) {
      return [`${entry.person.name}: nothing recorded`];
    }
    return line.kind === "partly-saved" && line.theirs
      ? [`${entry.person.name}: part missing`]
      : [];
  });
  return names.length > 0 ? names.join(", ") : null;
}

export function takeLine(entry: TakePersonInput): TakeLine {
  const { line } = entry;
  const clips = clipText(entry);
  const base = { key: entry.person.name, name: entry.person.name };
  switch (line.kind) {
    case "saved":
      return {
        ...base,
        state: "done",
        detail: ["Saved", clips].filter(Boolean).join(" · "),
        retry: false,
      };
    case "saving": {
      const fraction = savingFraction(line.done, line.total);
      return {
        ...base,
        state: "running",
        detail: savingPercentText(line.done, line.total),
        progress: fraction,
        retry: false,
      };
    }
    case "saving-indeterminate":
      return { ...base, state: "running", detail: "Saving", retry: false };
    case "offline":
      return {
        ...base,
        state: "queued",
        detail: `Waiting for ${entry.person.name} to come back online`,
        retry: false,
      };
    case "land-failed":
      return {
        ...base,
        state: "failed",
        detail: "Couldn't add to the timeline",
        retry: true,
      };
    case "partly-saved":
      return {
        ...base,
        state: "needs-you",
        detail: [
          `Kept ${clockText(line.keptSec)} of ${clockText(line.takeSec)}`,
          line.theirs
            ? `${clockText(line.takeSec - line.keptSec)} missing`
            : null,
          clips,
        ]
          .filter(Boolean)
          .join(" · "),
        retry: false,
      };
    case "not-recorded":
      return {
        ...base,
        state: "failed",
        detail: [
          line.theirs ? "Nothing recorded on their device" : "Not recorded",
          clips,
        ]
          .filter(Boolean)
          .join(" · "),
        retry: false,
      };
  }
}

function aggregate(
  lines: TakeLine[],
  live: boolean,
): Pick<TakeRow, "state" | "progress"> {
  if (live) return { state: "running" };
  if (lines.some((line) => line.state === "failed")) return { state: "failed" };
  if (lines.some((line) => line.state === "needs-you")) {
    return { state: "needs-you" };
  }
  const running = lines.filter((line) => line.state === "running");
  if (running.length > 0) {
    if (running.some((line) => line.progress === undefined)) {
      return { state: "running" };
    }
    const total = lines.reduce(
      (sum, line) => sum + (line.state === "done" ? 1 : (line.progress ?? 0)),
      0,
    );
    return { state: "running", progress: savingFraction(total, lines.length) };
  }
  if (lines.some((line) => line.state === "queued")) return { state: "queued" };
  return { state: "done" };
}

export function takeRow(take: TakeInput): TakeRow {
  const lines = take.people.map(takeLine);
  const live = take.live === true;
  const { state, progress } = aggregate(lines, live);
  const length = clockText(live ? take.lengthSec : Math.round(take.lengthSec));
  const people = plural(take.people.length, "person", "people");
  const clips = live ? null : clipSummary(take.people);
  const problems = live ? null : problemSummary(take.people);
  return {
    id: take.id,
    title: `Take ${take.number}`,
    detail: live
      ? `Recording · ${length} · ${people}`
      : [length, people, problems, clips].filter(Boolean).join(" · "),
    state,
    progress,
    hear: state === "done",
    lines,
  };
}

export function takesTrayModel(takes: readonly TakeInput[]): TakeRow[] {
  return [...takes].sort((a, b) => a.number - b.number).map(takeRow);
}
