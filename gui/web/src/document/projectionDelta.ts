import type { ProjectView } from "../types/project";
import { type Audience, isAudience } from "../utils/can";
import type { WordsOp } from "./seatWords";

const roots = [
  "project_path",
  "meta",
  "timeline_duration_sec",
  "tracks",
  "clips",
  "chapters",
  "pending_edits",
  "session_suggestions",
  "edit_boundaries",
  "applied_edits",
  "effects_by_track",
  "envelopes",
  "social_clips",
  "comments",
  "render_status",
  "edit_impact",
  "history",
  "transcript",
  "deliver_skip",
  "deliver_empty",
  "video",
] as const;
export type Root = (typeof roots)[number];
const collections = [
  "tracks",
  "chapters",
  "pending_edits",
  "session_suggestions",
  "edit_boundaries",
  "envelopes",
  "social_clips",
  "comments",
  "clip_rows",
  "effect_rows",
  "render_tracks",
  "invalidations",
  "impact_segments",
  "history_groups",
  "history_entries",
  "utterances",
  "applied_records",
  "program_shots",
] as const;
type Collection = (typeof collections)[number];
type Section = Root | Collection;
type ObjectValue = Record<string, unknown>;
type Splice<T> = { index: number; delete: number; insert: T };
type Span = { row: number; index: number; count: number };
type TextPart = { literal: string } | Span;
type InsertedUtterance = {
  header: ObjectValue;
  text: TextPart;
};
type RowUpdate = {
  index: number;
  set: ObjectValue;
  unset: string[];
  text?: Splice<string>;
  point_edits?: Rows;
};
type Rows = {
  before_count: number;
  splices: Splice<(ObjectValue | InsertedUtterance)[]>[];
  updates: RowUpdate[];
  row_encoding?: "predecessor-spans";
};
type Operation =
  | { type: "replace"; section: Section; parent: string | null; value: unknown }
  | { type: "remove"; section: Section; parent: string | null }
  | ({ type: "rows"; section: Collection; parent: string | null } & Rows);
export type ProjectionDelta = {
  base_seq: number;
  base_token: string;
  projection: string;
  audience: Audience;
  operations: Operation[];
  /** Applied after the row ops, to rows that hold no words. */
  words?: WordsOp;
};

const groups: Partial<Record<Root, readonly string[]>> = {
  clips: ["tracks"],
  applied_edits: ["records"],
  effects_by_track: [],
  render_status: ["tracks", "invalidations"],
  edit_impact: ["segments"],
  history: ["groups", "entries"],
  transcript: ["utterances"],
  video: ["shots"],
};
const children: Record<string, [Root, string]> = {
  clip_rows: ["clips", "tracks"],
  effect_rows: ["effects_by_track", ""],
  render_tracks: ["render_status", "tracks"],
  invalidations: ["render_status", "invalidations"],
  impact_segments: ["edit_impact", "segments"],
  history_groups: ["history", "groups"],
  history_entries: ["history", "entries"],
  utterances: ["transcript", "utterances"],
  applied_records: ["applied_edits", "records"],
  program_shots: ["video", "shots"],
};
const memberSections: Record<string, Collection> = {
  records: "applied_records",
  invalidations: "invalidations",
  segments: "impact_segments",
  groups: "history_groups",
  entries: "history_entries",
  utterances: "utterances",
  shots: "program_shots",
};
const forbidden = new Set(["__proto__", "constructor", "prototype"]);
const rootSet = new Set<string>(roots);
const collectionSet = new Set<string>(collections);
const projectionSet = new Set([
  "shell",
  "full",
  "detail",
  "comments",
  "tracks",
  "clips",
  "fx",
  "envelopes",
  "mix",
  "transcript_audio",
  "program",
]);
const SPAN_FIELDS = new Set(["row", "index", "count"]);
const INSERTED_FIELDS = new Set(["header", "text"]);
const LITERAL_FIELDS = new Set(["literal"]);
const SPLICE_FIELDS = new Set(["index", "delete", "insert"]);
const ROW_UPDATE_PLAIN_FIELDS = new Set(["index", "set", "unset"]);
const ROW_UPDATE_UTTERANCE_FIELDS = new Set(["index", "set", "unset", "text"]);
const ROW_UPDATE_ENVELOPE_FIELDS = new Set([
  "index",
  "set",
  "unset",
  "point_edits",
]);
const POINT_EDITS_FIELDS = new Set(["before_count", "splices", "updates"]);
const DELTA_FIELDS = new Set([
  "base_seq",
  "base_token",
  "projection",
  "audience",
  "operations",
]);
const WORDS_OP_FIELDS = new Set([
  "type",
  "section",
  "parent",
  "detail",
  "runs",
  "recordings",
]);
const REPLACE_OP_FIELDS = new Set(["type", "section", "parent", "value"]);
const REMOVE_OP_FIELDS = new Set(["type", "section", "parent"]);
const ROWS_OP_FIELDS = new Set([
  "type",
  "section",
  "parent",
  "before_count",
  "splices",
  "updates",
  "row_encoding",
]);
const HAS_SURROGATE = /[\uD800-\uDFFF]/;
const MAX_ITEMS = 200_000;
const MAX_TEXT = 4_000_000;
function fail(): never {
  throw new Error("Invalid document delta or missing predecessor");
}
function object(value: unknown): ObjectValue {
  if (!value || typeof value !== "object" || Array.isArray(value))
    return fail();
  return value as ObjectValue;
}
function integer(value: unknown, max = MAX_ITEMS): number {
  if (
    typeof value !== "number" ||
    !Number.isSafeInteger(value) ||
    value < 0 ||
    value > max
  )
    return fail();
  return value;
}
function string(value: unknown, max = MAX_TEXT): string {
  if (typeof value !== "string" || value.length > max) return fail();
  return value;
}
function array(value: unknown): unknown[] {
  if (!Array.isArray(value) || value.length > MAX_ITEMS) return fail();
  return value;
}
function fields(value: ObjectValue, allowed: ReadonlySet<string>): void {
  for (const key in value) {
    if (Object.hasOwn(value, key) && !allowed.has(key)) fail();
  }
}
function safeData(
  value: unknown,
  budget = { nodes: 500_000 },
  depth = 0,
): void {
  if (--budget.nodes < 0 || depth > 24) fail();
  if (typeof value === "string") {
    string(value);
    return;
  }
  if (value === null || typeof value === "boolean") return;
  if (typeof value === "number" && Number.isFinite(value)) return;
  if (Array.isArray(value)) {
    array(value);
    for (let i = 0; i < value.length; i++) {
      safeData(value[i], budget, depth + 1);
    }
    return;
  }
  const record = object(value);
  for (const key in record) {
    if (!Object.hasOwn(record, key)) continue;
    if (forbidden.has(key)) fail();
    safeData(record[key], budget, depth + 1);
  }
}
function span(value: ObjectValue): Span {
  fields(value, SPAN_FIELDS);
  return {
    row: integer(value.row),
    index: integer(value.index, MAX_TEXT),
    count: integer(value.count, MAX_TEXT),
  };
}
function inserted(value: unknown): InsertedUtterance {
  const row = object(value);
  fields(row, INSERTED_FIELDS);
  const header = object(row.header);
  if ("words" in header || "text" in header) fail();
  const text = object(row.text);
  let part: TextPart;
  if ("literal" in text) {
    fields(text, LITERAL_FIELDS);
    part = { literal: string(text.literal) };
  } else part = span(text);
  return { header, text: part };
}
function splice<T>(value: unknown, parse: (value: unknown) => T): Splice<T> {
  const edit = object(value);
  fields(edit, SPLICE_FIELDS);
  return {
    index: integer(edit.index, MAX_TEXT),
    delete: integer(edit.delete, MAX_TEXT),
    insert: parse(edit.insert),
  };
}
function rows(value: ObjectValue, section: Collection | "points"): Rows {
  const encoded = section === "utterances";
  if (
    encoded
      ? value.row_encoding !== "predecessor-spans"
      : "row_encoding" in value
  )
    fail();
  const rawSplices = array(value.splices);
  const edits = new Array<Splice<(ObjectValue | InsertedUtterance)[]>>(
    rawSplices.length,
  );
  for (let i = 0; i < rawSplices.length; i++) {
    edits[i] = splice(rawSplices[i], (values) => {
      const items = array(values);
      const parsed = new Array<ObjectValue | InsertedUtterance>(items.length);
      for (let j = 0; j < items.length; j++) {
        parsed[j] = encoded ? inserted(items[j]) : object(items[j]);
      }
      return parsed;
    });
  }
  const updateFields = encoded
    ? ROW_UPDATE_UTTERANCE_FIELDS
    : section === "envelopes"
      ? ROW_UPDATE_ENVELOPE_FIELDS
      : ROW_UPDATE_PLAIN_FIELDS;
  const rawUpdates = array(value.updates);
  const updates = new Array<RowUpdate>(rawUpdates.length);
  for (let i = 0; i < rawUpdates.length; i++) {
    const update = object(rawUpdates[i]);
    const index = integer(update.index);
    const patched = encoded || section === "envelopes";
    fields(update, updateFields);
    const set = object(update.set);
    const rawUnset = array(update.unset);
    const unset = new Array<string>(rawUnset.length);
    for (let j = 0; j < rawUnset.length; j++) {
      unset[j] = string(rawUnset[j], 128);
    }
    if (patched && ("words" in set || "text" in set || "points" in set)) fail();
    const result: RowUpdate = { index, set, unset };
    if ("text" in update) result.text = splice(update.text, string);
    if ("point_edits" in update) {
      const points = object(update.point_edits);
      fields(points, POINT_EDITS_FIELDS);
      result.point_edits = rows(points, "points");
    }
    updates[i] = result;
  }
  return {
    before_count: integer(value.before_count),
    splices: edits,
    updates,
    ...(encoded ? { row_encoding: "predecessor-spans" } : {}),
  };
}
function isRoot(value: string): value is Root {
  return rootSet.has(value);
}
function isCollection(value: string): value is Collection {
  return collectionSet.has(value);
}
export function parseProjectionDelta(value: unknown): ProjectionDelta {
  safeData(value);
  const delta = object(value);
  fields(delta, DELTA_FIELDS);
  const baseToken = string(delta.base_token, 64);
  if (!/^[a-f0-9]{64}$/.test(baseToken)) fail();
  const operations = array(delta.operations);
  if (operations.length > 4096) fail();
  const projection = string(delta.projection, 32);
  const audience = delta.audience;
  if (!isAudience(audience)) fail();
  if (!projectionSet.has(projection)) fail();
  let words: ObjectValue | undefined;
  const rowOps: ObjectValue[] = [];
  for (let i = 0; i < operations.length; i++) {
    const op = object(operations[i]);
    if (op.type === "words") {
      if (words !== undefined) fail();
      words = op;
    } else {
      rowOps.push(op);
    }
  }
  if (words) {
    fields(words, WORDS_OP_FIELDS);
    if (words.section !== "words" || words.parent !== null) fail();
  }
  const seenSections = new Set<string>();
  const seenClipTracks = new Set<string>();
  const seenEffectTracks = new Set<string>();
  const parsedOps = new Array<Operation>(rowOps.length);
  for (let i = 0; i < rowOps.length; i++) {
    const op = rowOps[i]!;
    const section = string(op.section, 64);
    if (!isRoot(section) && !isCollection(section)) return fail();
    const parent = op.parent === null ? null : string(op.parent, 512);
    if (
      (section === "clip_rows" || section === "effect_rows") !==
      (parent !== null)
    )
      fail();
    if (parent === null) {
      if (seenSections.has(section)) fail();
      seenSections.add(section);
    } else if (section === "clip_rows") {
      if (seenClipTracks.has(parent)) fail();
      seenClipTracks.add(parent);
    } else {
      if (seenEffectTracks.has(parent)) fail();
      seenEffectTracks.add(parent);
    }
    if (op.type === "replace") {
      fields(op, REPLACE_OP_FIELDS);
      if (isCollection(section)) {
        const rawValues = array(op.value);
        for (let j = 0; j < rawValues.length; j++) {
          const row = object(rawValues[j]);
          if (section === "utterances" && "words" in row) fail();
        }
      } else if (section === "project_path") string(op.value);
      else if (section === "timeline_duration_sec") {
        if (typeof op.value !== "number") fail();
      } else if (section === "deliver_skip") {
        const rawOutputs = array(op.value);
        for (let j = 0; j < rawOutputs.length; j++) string(rawOutputs[j]);
      } else if (
        !(
          (section === "transcript" || section === "video") &&
          op.value === null
        )
      )
        object(op.value);
      parsedOps[i] = { type: "replace", section, parent, value: op.value };
      continue;
    }
    if (op.type === "remove") {
      if (isRoot(section)) fail();
      fields(op, REMOVE_OP_FIELDS);
      parsedOps[i] = { type: "remove", section, parent };
      continue;
    }
    if (op.type !== "rows" || !isCollection(section)) return fail();
    fields(op, ROWS_OP_FIELDS);
    parsedOps[i] = { type: "rows", section, parent, ...rows(op, section) };
  }
  return {
    base_seq: integer(delta.base_seq, Number.MAX_SAFE_INTEGER),
    base_token: baseToken,
    projection,
    audience,
    ...(words ? { words: words as unknown as WordsOp } : {}),
    operations: parsedOps,
  };
}

type SectionStore = {
  plain: Map<string, unknown>;
  clipRows: Map<string, unknown>;
  effectRows: Map<string, unknown>;
};

function splitTouched(
  view: ProjectView,
  touched: ReadonlySet<string>,
): SectionStore {
  const plain = new Map<string, unknown>();
  const clipRows = new Map<string, unknown>();
  const effectRows = new Map<string, unknown>();
  for (const root of roots) {
    if (!touched.has(root) || !Object.hasOwn(view, root)) continue;
    const value: unknown = view[root];
    const members = groups[root];
    if (!members || value === null) {
      plain.set(root, value);
      continue;
    }
    const record = object(value);
    if (root === "effects_by_track") {
      plain.set(root, {});
      for (const track in record) {
        if (Object.hasOwn(record, track)) effectRows.set(track, record[track]);
      }
      continue;
    }
    const meta: ObjectValue = {};
    for (const field in record) {
      if (Object.hasOwn(record, field) && !members.includes(field)) {
        meta[field] = record[field];
      }
    }
    plain.set(root, meta);
    for (const member of members) {
      if (!(member in record)) continue;
      const part = record[member];
      if (member === "tracks") {
        if (root === "clips") {
          meta.tracks = {};
          const tracksRecord = object(part);
          for (const track in tracksRecord) {
            if (Object.hasOwn(tracksRecord, track))
              clipRows.set(track, tracksRecord[track]);
          }
        } else {
          plain.set(
            "render_tracks",
            Object.entries(object(part)).map(([key, val]) => ({
              key,
              value: val,
            })),
          );
        }
      } else {
        const targetSection = memberSections[member];
        if (!targetSection) fail();
        plain.set(targetSection, part);
      }
    }
  }
  return { plain, clipRows, effectRows };
}
function range(index: number, count: number, length: number): void {
  if (index > length || count > length - index) fail();
}
type ApplyBudget = { items: number; text: number };
function spend(
  budget: ApplyBudget,
  kind: keyof ApplyBudget,
  count: number,
): void {
  budget[kind] -= count;
  if (budget[kind] < 0) fail();
}
function textSpan(
  part: TextPart,
  previous: ObjectValue[],
  budget: ApplyBudget,
): string {
  if ("literal" in part) return part.literal;
  const text = string(object(previous[part.row]).text);
  spend(budget, "text", text.length);
  if (!HAS_SURROGATE.test(text)) {
    range(part.index, part.count, text.length);
    return text.slice(part.index, part.index + part.count);
  }
  const value = Array.from(text);
  range(part.index, part.count, value.length);
  return value.slice(part.index, part.index + part.count).join("");
}
function restore(
  row: InsertedUtterance,
  previous: ObjectValue[],
  budget: ApplyBudget,
): ObjectValue {
  return { ...row.header, text: textSpan(row.text, previous, budget) };
}
function applyRows(
  input: unknown,
  op: Rows,
  budget: ApplyBudget,
): ObjectValue[] {
  const source = array(input);
  spend(budget, "items", source.length);
  if (source.length !== op.before_count) fail();
  for (let i = 0; i < source.length; i++) {
    object(source[i]);
  }
  const previous = source as ObjectValue[];
  let output: ObjectValue[];
  if (op.splices.length === 0) {
    output = previous.slice();
  } else {
    output = [];
    let cursor = 0;
    for (let s = 0; s < op.splices.length; s++) {
      const edit = op.splices[s]!;
      range(edit.index, edit.delete, previous.length);
      if (edit.index < cursor) fail();
      for (let i = cursor; i < edit.index; i++) {
        output.push(previous[i]!);
      }
      for (let j = 0; j < edit.insert.length; j++) {
        const value = edit.insert[j];
        output.push(
          op.row_encoding
            ? restore(inserted(value), previous, budget)
            : object(value),
        );
        if (output.length > MAX_ITEMS) fail();
      }
      cursor = edit.index + edit.delete;
    }
    for (let i = cursor; i < previous.length; i++) {
      output.push(previous[i]!);
    }
  }
  if (output.length > MAX_ITEMS) fail();
  const seen = new Set<number>();
  for (let u = 0; u < op.updates.length; u++) {
    const update = op.updates[u]!;
    if (seen.has(update.index) || update.index >= output.length) fail();
    seen.add(update.index);
    const row: ObjectValue = { ...output[update.index], ...update.set };
    output[update.index] = row;
    for (let f = 0; f < update.unset.length; f++) {
      const field = update.unset[f]!;
      if (forbidden.has(field)) fail();
      delete row[field];
    }
    if (update.point_edits)
      row.points = applyRows(row.points, update.point_edits, budget);
    if (update.text) {
      const text = string(row.text ?? "");
      spend(budget, "text", text.length + update.text.insert.length);
      const edit = update.text;
      if (!HAS_SURROGATE.test(text)) {
        range(edit.index, edit.delete, text.length);
        row.text =
          text.slice(0, edit.index) +
          edit.insert +
          text.slice(edit.index + edit.delete);
      } else {
        const value = Array.from(text);
        range(edit.index, edit.delete, value.length);
        row.text =
          value.slice(0, edit.index).join("") +
          edit.insert +
          value.slice(edit.index + edit.delete).join("");
      }
      string(row.text);
    }
  }
  return output;
}

function mapToObject(map: Map<string, unknown>): ObjectValue {
  const target: ObjectValue = {};
  for (const [key, value] of map) {
    if (key === "__proto__") {
      Object.defineProperty(target, key, {
        value,
        enumerable: true,
        writable: true,
        configurable: true,
      });
    } else {
      target[key] = value;
    }
  }
  return target;
}

/**
 * The host diffs its whole history, but a page that never opened History holds
 * none of the groups or entries those rows splice into. While they are
 * unhydrated, rows that do not line up with the page's own are skipped, not
 * failed, so the head and flags in the `history` replace land and the delta
 * needs no refetch.
 */
export function applyProjectionDelta(
  before: ProjectView,
  delta: ProjectionDelta,
): ProjectView {
  const budget: ApplyBudget = { items: 1_000_000, text: 8_000_000 };
  const touched = new Set<string>();
  const groupsUnloaded = before.meta.hydration?.history_groups === false;
  const activeOps: Operation[] = [];
  for (let i = 0; i < delta.operations.length; i++) {
    const op = delta.operations[i]!;
    if (
      groupsUnloaded &&
      op.type === "rows" &&
      (op.section === "history_groups" || op.section === "history_entries") &&
      op.before_count !==
        (before.history?.[
          op.section === "history_groups" ? "groups" : "entries"
        ]?.length ?? 0)
    )
      continue;
    touched.add(children[op.section]?.[0] ?? op.section);
    activeOps.push(op);
  }
  const { plain, clipRows, effectRows } = splitTouched(before, touched);
  for (let i = 0; i < activeOps.length; i++) {
    const op = activeOps[i]!;
    if (op.section === "clip_rows") {
      const track = op.parent!;
      if (op.type === "remove") clipRows.delete(track);
      else if (op.type === "replace") clipRows.set(track, op.value);
      else clipRows.set(track, applyRows(clipRows.get(track), op, budget));
    } else if (op.section === "effect_rows") {
      const track = op.parent!;
      if (op.type === "remove") effectRows.delete(track);
      else if (op.type === "replace") effectRows.set(track, op.value);
      else effectRows.set(track, applyRows(effectRows.get(track), op, budget));
    } else {
      if (op.type === "remove") plain.delete(op.section);
      else if (op.type === "replace") plain.set(op.section, op.value);
      else plain.set(op.section, applyRows(plain.get(op.section), op, budget));
    }
  }
  const result: Record<string, unknown> = { ...before };
  for (const root of roots) {
    if (!touched.has(root)) continue;
    if (!plain.has(root)) {
      delete result[root];
      continue;
    }
    const value = plain.get(root);
    result[root] =
      groups[root] && value !== null ? { ...object(value) } : value;
  }
  for (const [section, [root, member]] of Object.entries(children)) {
    if (!touched.has(root) || result[root] === null) continue;
    const parent = object(result[root]);
    if (section === "clip_rows") {
      parent.tracks = mapToObject(clipRows);
    } else if (section === "effect_rows") {
      result[root] = mapToObject(effectRows);
    } else {
      if (!plain.has(section)) continue;
      const value = plain.get(section);
      parent[member] =
        section === "render_tracks"
          ? Object.fromEntries(
              array(value).map((row) => {
                const entry = object(row);
                return [string(entry.key), entry.value];
              }),
            )
          : value;
    }
  }
  return result as unknown as ProjectView;
}

export function applyOrderedCommentRows(
  input: unknown,
  edits: unknown,
): unknown[] {
  safeData(edits);
  const value = object(edits);
  fields(value, POINT_EDITS_FIELDS);
  return applyRows(input, rows(value, "comments"), {
    items: 1_000_000,
    text: 8_000_000,
  });
}
