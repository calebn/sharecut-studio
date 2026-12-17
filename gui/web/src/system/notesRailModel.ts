/**
 * The Notes rail's rows: markers and text notes in the order they were made on
 * the recording clock. Pure, so the rail, its stories and its tests share one
 * set of rules about who sees what.
 */

/** "hosts" is host and producers; guests never see it unless they wrote it. */
export type NoteVisibility = "everyone" | "hosts";
export type NoteViewer = "host" | "producer" | "guest";

export type NoteAuthor = {
  id?: string;
  name: string;
  colorIndex?: number;
};

type NoteItemBase = {
  id: string;
  author: NoteAuthor;
  /** "12:04" on the recording clock. Null for a session-level note. */
  time: string | null;
  /**
   * The take it was made in, counted from 1. Set only once the room has had more
   * than one take, since each take's clock starts again at 0:00: rows then sort
   * take by take under a "Take 2" divider.
   */
  take?: number;
  /**
   * Creation sequence (server `created_ns`) used to tie-break rows with the
   * same take and clock time.
   */
  seq?: number;
  /** Written by the viewer, by participant id (so a namesake is not mistaken for them). Unset when unknown. */
  mine?: boolean;
};

export type MarkerNoteItem = NoteItemBase & {
  kind: "marker";
};

export type TextNoteItem = NoteItemBase & {
  kind: "note";
  /** The typed words. */
  text: string;
  visibility: NoteVisibility;
};

export type NoteItem = MarkerNoteItem | TextNoteItem;

/** What the composer hands to `onSend`. */
export type NoteDraft = {
  text: string;
  time: string | null;
  everyone: boolean;
};

const CLOCK = /^\d+(?::\d{1,2}){1,2}$/;

/** Seconds for "12:04" or "1:02:03". Anything else has no place on the clock. */
function clockSeconds(time: string): number {
  if (!CLOCK.test(time)) return Number.POSITIVE_INFINITY;
  return time.split(":").reduce((total, part) => total * 60 + Number(part), 0);
}

/**
 * Chronological, take by take: a session-level note (no time) lands at the
 * session start, so it sorts first. Equal times tie-break by `seq` when both
 * items carry a finite sequence number, and otherwise keep the order the items
 * arrive in, so ids are never compared as strings ("n10" before "n2").
 */
export function sortNotes(items: readonly NoteItem[]): NoteItem[] {
  return [...items].sort(
    (a, b) =>
      (a.take ?? 0) - (b.take ?? 0) ||
      compareTime(a.time, b.time) ||
      compareSeq(a.seq, b.seq),
  );
}

/** Sorted rows split into runs of one take each; one run with no take when none is set. */
export function notesByTake(
  rows: readonly NoteItem[],
): { take: number | undefined; items: NoteItem[] }[] {
  const runs: { take: number | undefined; items: NoteItem[] }[] = [];
  for (const item of rows) {
    const last = runs.at(-1);
    if (last && last.take === item.take) last.items.push(item);
    else runs.push({ take: item.take, items: [item] });
  }
  return runs;
}

function compareTime(a: string | null, b: string | null): number {
  if (a === null || b === null) return a === b ? 0 : a === null ? -1 : 1;
  const left = clockSeconds(a);
  const right = clockSeconds(b);
  if (left === right) return 0;
  return left < right ? -1 : 1;
}

function compareSeq(a: number | undefined, b: number | undefined): number {
  if (
    typeof a !== "number" ||
    !Number.isFinite(a) ||
    typeof b !== "number" ||
    !Number.isFinite(b)
  ) {
    return 0;
  }
  if (a === b) return 0;
  return a < b ? -1 : 1;
}

/**
 * Hosts and producers see every row. A guest sees the markers, the notes sent
 * to everyone, and their own notes (matched by stable participant id, or
 * `mine === true` when `author.id` is absent). Hosts-only notes stay out of a
 * guest's list so the guest never sees a row they cannot act on.
 */
export function visibleNotes(
  items: readonly NoteItem[],
  viewer: NoteViewer,
  selfId: string,
): NoteItem[] {
  if (viewer !== "guest") return [...items];
  return items.filter(
    (item) =>
      item.kind === "marker" ||
      item.visibility === "everyone" ||
      (item.author.id !== undefined
        ? selfId !== "" && item.author.id === selfId
        : item.mine === true),
  );
}

/** A hosts-only text note: its row carries the lock. Markers are never restricted. */
export function isRestrictedNote(item: NoteItem): boolean {
  return item.kind === "note" && item.visibility === "hosts";
}

/** The row's one line. A marker says so; a note is its text. */
export function noteSnippet(item: NoteItem): string {
  return item.kind === "marker" ? "Marker" : item.text.trim();
}

/** Send stays off until the draft has a word that is not only spaces. */
export function canSendNote(draft: string): boolean {
  return draft.trim().length > 0;
}
