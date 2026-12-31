import type {
  HistoryEntryId,
  HistoryGroup,
  ProjectView,
} from "../types/project";
import { type EntryPlace, entryPlace } from "./entryUndone";
import { formatTimeShort } from "./time";

export type HistoryStepContext = {
  trackName: (trackId: string) => string | undefined;
};

export type HistoryStep = { label: string; hidden: boolean };

const PLAIN_SERVER_TITLES: ReadonlySet<string> = new Set([
  "record_land",
  "skip_session_suggestion",
  "select_session_take",
  "accept_session_suggestion",
  "remap_session_track",
  "stamp_review_gate",
]);
const PLAIN_OPERATIONS: Readonly<Record<string, string>> = {
  apply_auto_edits: "Applied the suggested edits",
  apply_ducking: "Lowered music under speech",
  apply_prefix_edits: "Applied the edits",
  apply_suggested_actions: "Applied the suggested edits",
  apply_word_list: "Applied the word list",
  approve_edits: "Approved edits",
  approve_split: "Approved a split",
  balance_levels: "Balanced the levels",
  change_effect: "Changed an effect",
  crossfade_joins: "Smoothed the joins",
  delete_clips: "Deleted clips",
  duplicate_segment: "Duplicated a section",
  episode_setup: "Changed a review check",
  extract_room_tone_beds: "Found the room tone",
  fade_joins: "Smoothed the joins",
  fill_gate_holes: "Filled the gaps",
  fill_with_room_tone: "Filled with room tone",
  import_media_batch: "Imported audio",
  insert_gap: "Inserted a gap",
  insert_room_tone_pad: "Added room tone",
  insert_segment: "Inserted a section",
  move_by_text: "Moved a passage",
  move_clips: "Moved clips",
  move_lane_span: "Moved a section",
  move_segment: "Moved a section",
  paste_segment: "Pasted a section",
  precorrect_transcript: "Corrected the transcript",
  correct_word: "Corrected a word",
  add_chapter: "Added a chapter",
  add_glossary_entry: "Added to the word list",
  remove_glossary_entry: "Removed from the word list",
  set_expected_speaker_count: "Set the speaker count",
  set_transcript_context: "Changed transcript settings",
  set_transcript_vocabulary: "Changed names and terms",
  propose_chapter: "Suggested a chapter",
  propose_delete_clips: "Suggested deleting clips",
  propose_ducking: "Suggested lowering music",
  propose_envelope: "Suggested a volume change",
  propose_split: "Suggested a split",
  punch_delete: "Deleted a section",
  record_discard_take: "Discarded a take",
  record_land_media_repair: "Repaired a recording",
  record_land_rollback: "Undid a recording",
  rename_project: "Renamed the episode",
  rename_session: "Renamed a session",
  reorder_track: "Reordered tracks",
  resolve_triage_item: "Resolved a review item",
  restore_clip_bleed: "Restored a clip",
  revert_applied_edit: "Restored a cut",
  ripple_delete: "Deleted a section",
  ripple_delete_clips: "Deleted clips",
  ripple_delete_text: "Deleted a passage",
  roll_clip_join: "Moved a join",
  set_clip_fade: "Changed a fade",
  set_clips_fade: "Changed fades",
  set_clip_gain: "Changed a clip's level",
  set_clips_gain: "Changed clip levels",
  set_clip_join: "Changed a join",
  set_clip_join_mode: "Changed a join",
  set_effect_bypass: "Switched an effect",
  set_join_fade_limit: "Changed a join",
  set_track_media: "Changed a track's audio",
  set_track_meta: "Changed a track's details",
  shorten_word_gaps: "Shortened pauses",
  split_clip: "Split a clip",
  split_clips_at: "Split clips",
  split_speakers: "Split speakers",
  stamp_review_gate: "Changed a review check",
  strip_silence: "Removed silence",
  trim_clip_edge: "Trimmed a clip",
  update_pending_edit: "Changed a suggested edit",
  update_segment: "Changed a section",
};
const MINUS = "−";
const EN_DASH = "–";
const FALLBACK_LABEL = "Changed the episode";
export const ROOT_LABEL = "Started the episode";

export function historyStepContext(
  project: Pick<ProjectView, "tracks"> | null | undefined,
): HistoryStepContext {
  const byId = new Map<string, string>();
  for (const track of project?.tracks ?? []) {
    if (track.label && !byId.has(track.id)) byId.set(track.id, track.label);
  }
  return {
    trackName: (trackId) => byId.get(trackId),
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
  const count = seconds(params.interval_count);
  if (count !== null && count > 1) {
    return `${verb} ${count} ranges`;
  }
  const excerpt = text(params.excerpt);
  if (excerpt) {
    return `${verb} "${excerpt.replace(/["\u201c\u201d]/g, "'")}"`;
  }
  const start = seconds(params.timeline_start);
  const end = seconds(params.timeline_end);
  if (start !== null && end !== null) {
    return `${verb} ${formatTimeShort(start)}${EN_DASH}${formatTimeShort(end)}`;
  }
  return verb;
}

export function historyStepPlace(
  history: ProjectView["history"],
  group: HistoryGroup,
): EntryPlace {
  const id = group.after_id ?? group.id;
  return id === undefined
    ? "unknown"
    : entryPlace(history, id as HistoryEntryId);
}

export function isRootStep(group: HistoryGroup): boolean {
  return operationOf(group) === "initial";
}

export function historyStep(
  group: HistoryGroup,
  ctx: HistoryStepContext,
): HistoryStep {
  const operation = operationOf(group).replace(/\s+/g, "_");
  const params = group.params ?? {};
  const name = (): string | undefined => {
    const id = text(params.track_id);
    return (
      (id ? ctx.trackName(id) : undefined) ??
      text(params.track_label) ??
      undefined
    );
  };
  const trackRef = (): string => {
    const known = name();
    return known ? `track ${known}` : "a track";
  };
  const shown = (label: string): HistoryStep => ({ label, hidden: false });
  switch (operation) {
    case "render_preview":
      return { label: "Updated the mix", hidden: true };
    case "keep_export_facts":
      return { label: "Saved the export's details", hidden: true };
    case "run_review_state":
      return { label: "Updated the review checks", hidden: true };
    case "set_deliver_skip": {
      const titles: Record<string, string> = {
        chapters: "Chapters",
        listen: "Listen link",
        feed: "Show notes and feed",
        clips: "Clips",
      };
      const outTitle = titles[text(params.output) ?? ""] ?? "output";
      return shown(
        `${params.skip === false ? "Included" : "Skipped"} ${outTitle}`,
      );
    }
    case "initial":
      return shown(ROOT_LABEL);
    case "set_track_mute":
      return shown(
        `${params.muted === false ? "Unmuted" : "Muted"} ${
          Array.isArray(params.track_ids)
            ? `${params.track_ids.length} tracks`
            : trackRef()
        }`,
      );
    case "set_track_volume": {
      const db = seconds(params.fader_db);
      return shown(
        db === null
          ? `Changed ${name() ?? "a track"}${name() ? "" : "'s"} level`
          : `Set ${name() ?? "a track's"} level to ${levelText(db)} dB`,
      );
    }
    case "add_track":
    case "add_empty_track":
      return shown(`Added ${trackRef()}`);
    case "merge_speaker_lane": {
      const [from, into] = [text(params.from_label), text(params.to_label)];
      return shown(
        from && into ? `Merged ${from} into ${into}` : "Merged two tracks",
      );
    }
    case "remove_track":
      return shown(`Removed ${trackRef()}`);
    case "restore_history":
      return shown(
        `Went back to ${text(params.to_title) ?? "an earlier point"}`,
      );
    case "edit_selected_range":
      return shown(
        rangeLabel(
          params.propose === true
            ? params.action === "mute"
              ? "Suggested mute"
              : "Suggested cut"
            : params.action === "mute"
              ? "Muted"
              : "Cut",
          params,
        ),
      );
    default:
      return shown(
        (PLAIN_SERVER_TITLES.has(operation) ? text(group.title) : null) ??
          PLAIN_OPERATIONS[operation] ??
          sentence(operation),
      );
  }
}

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

/** The step that a history entry made, when History lists it. */
export function historyStepOf(
  project: ProjectView | null | undefined,
  entry: HistoryEntryId | null,
): string | undefined {
  if (!project || entry === null) return undefined;
  const group = project.history.groups.find(
    (each) => (each.after_id ?? each.id) === entry,
  );
  const step = group && historyStep(group, historyStepContext(project));
  return step && !step.hidden ? step.label : undefined;
}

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
