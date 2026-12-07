import { type EntryPlace, entryPlace } from "../feedback/entryUndone";
import type {
  HistoryEntryId,
  HistoryGroup,
  ProjectView,
} from "../types/project";
import { formatTimeShort } from "./time";

export type HistoryStepContext = {
  trackName: (trackId: string) => string | undefined;
};

export type HistoryStep = { label: string; hidden: boolean };

/** Operations whose server title already reads in plain words. */
const PLAIN_SERVER_TITLES: ReadonlySet<string> = new Set([
  "record_land",
  "skip_session_suggestion",
  "select_session_take",
  "accept_session_suggestion",
  "remap_session_track",
]);
const MINUS = "−";
const EN_DASH = "–";
const FALLBACK_LABEL = "Changed the episode";
const ROOT_LABEL = "Started the episode";

export function historyStepContext(
  project: Pick<ProjectView, "tracks"> | null | undefined,
): HistoryStepContext {
  return {
    trackName: (trackId) =>
      project?.tracks.find((track) => track.id === trackId)?.label || undefined,
  };
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

function seconds(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function operationOf(group: HistoryGroup): string {
  const raw = group.operation ?? group.label ?? "";
  return raw
    .replace(/^(?:before|after)[\s_]+/i, "")
    .replace(/^pipeline:\s*/i, "")
    .trim();
}

function sentence(raw: string): string {
  const words = raw.replace(/[_\s]+/g, " ").trim();
  return words === ""
    ? FALLBACK_LABEL
    : `${words.charAt(0).toUpperCase()}${words.slice(1)}`;
}

function levelText(db: number): string {
  const rounded = Number(db.toFixed(1));
  return `${rounded < 0 ? MINUS : ""}${Math.abs(rounded)}`;
}

function rangeLabel(verb: string, params: Record<string, unknown>): string {
  const excerpt = text(params.excerpt);
  if (excerpt) {
    return `${verb} "${excerpt}"`;
  }
  const start = seconds(params.timeline_start);
  const end = seconds(params.timeline_end);
  if (start !== null && end !== null) {
    return `${verb} ${formatTimeShort(start)}${EN_DASH}${formatTimeShort(end)}`;
  }
  return verb;
}

/** Where the project's head sits against a step: its after-entry for an edit, its own entry for a snapshot. */
export function historyStepPlace(
  history: ProjectView["history"],
  group: HistoryGroup,
): EntryPlace {
  const id = group.after_id ?? group.id;
  return id === undefined
    ? "unknown"
    : entryPlace(history, id as HistoryEntryId);
}

/** True for the entry every project starts with. */
export function isRootStep(group: HistoryGroup): boolean {
  return operationOf(group) === "initial";
}

/** One saved step in plain words, or hidden when it is not an edit the person made. */
export function historyStep(
  group: HistoryGroup,
  ctx: HistoryStepContext,
): HistoryStep {
  const operation = operationOf(group).replace(/\s+/g, "_");
  const params = group.params ?? {};
  const name = (): string => {
    const id = text(params.track_id);
    return id ? (ctx.trackName(id) ?? id) : "a track";
  };
  const shown = (label: string): HistoryStep => ({ label, hidden: false });
  switch (operation) {
    case "render_preview":
      return { label: "Updated the mix", hidden: true };
    case "initial":
      return shown(ROOT_LABEL);
    case "set_track_mute":
      return shown(
        `${params.muted === false ? "Unmuted" : "Muted"} track ${name()}`,
      );
    case "set_track_volume": {
      const db = seconds(params.fader_db);
      return shown(
        db === null
          ? `Changed ${name()} level`
          : `Set ${name()} level to ${levelText(db)} dB`,
      );
    }
    case "add_track":
    case "add_empty_track":
      return shown(`Added track ${name()}`);
    case "remove_track":
      return shown(`Removed track ${name()}`);
    case "edit_selected_range":
      return shown(
        rangeLabel(params.action === "mute" ? "Muted" : "Cut", params),
      );
    default:
      break;
  }
  return shown(
    (PLAIN_SERVER_TITLES.has(operation) ? text(group.title) : null) ??
      sentence(operation),
  );
}

/** The row "You are here" marks: the newest visible step the project holds, or null at the very start. */
export function historyHereIndex(
  history: ProjectView["history"],
  ctx: HistoryStepContext,
): number | null {
  const groups = history.groups ?? [];
  for (let i = groups.length - 1; i >= 0; i -= 1) {
    const g = groups[i];
    if (!g || historyStep(g, ctx).hidden) continue;
    const place = historyStepPlace(history, g);
    if (place === "present" || place === "unknown") {
      return i;
    }
  }
  return null;
}

/** The label of the step Undo would take back, or undefined when there is none. */
export function undoStepLabel(
  project: ProjectView | null | undefined,
): string | undefined {
  if (!project) return undefined;
  const ctx = historyStepContext(project);
  const index = historyHereIndex(project.history, ctx);
  const group = index === null ? undefined : project.history.groups[index];
  if (!group || isRootStep(group)) return undefined;
  return historyStep(group, ctx).label;
}
