import {
  HISTORY_ROOT_ID,
  type HistoryEntryId,
  type HistoryEntryView,
  type HistoryGroup,
  type ProjectView,
} from "../types/project";

type History = ProjectView["history"];

type CachedEntries = {
  readonly length: number;
  readonly map: ReadonlyMap<string, number>;
};

type CachedGroups = {
  readonly length: number;
  readonly map: ReadonlyMap<string, number>;
  readonly beforeByAfter: ReadonlyMap<string, string | undefined>;
};

const EMPTY_POSITIONS: ReadonlyMap<string, number> = new Map();
const entriesCache = new WeakMap<readonly HistoryEntryView[], CachedEntries>();
const groupsCache = new WeakMap<readonly HistoryGroup[], CachedGroups>();

function cachedGroupIndex(groups: readonly HistoryGroup[]): CachedGroups {
  const existing = groupsCache.get(groups);
  if (existing && existing.length === groups.length) return existing;
  const map = new Map<string, number>();
  const beforeByAfter = new Map<string, string | undefined>();
  for (const g of groups) {
    if (g.id != null && g.index != null) map.set(g.id, g.index);
    if (g.before_id != null && g.before_index != null)
      map.set(g.before_id, g.before_index);
    if (g.after_id != null && g.after_index != null)
      map.set(g.after_id, g.after_index);
    if (g.after_id != null && !beforeByAfter.has(g.after_id))
      beforeByAfter.set(g.after_id, g.before_id);
  }
  const entry: CachedGroups = {
    length: groups.length,
    map,
    beforeByAfter,
  };
  groupsCache.set(groups, entry);
  return entry;
}

function positions(history: History): ReadonlyMap<string, number> {
  const entries = history.entries;
  if (entries && entries.length > 0) {
    const existing = entriesCache.get(entries);
    if (existing && existing.length === entries.length) return existing.map;
    const map = new Map<string, number>();
    for (const e of entries) map.set(e.id, e.index);
    entriesCache.set(entries, { length: entries.length, map });
    return map;
  }
  const groups = history.groups;
  if (groups && groups.length > 0) {
    return cachedGroupIndex(groups).map;
  }
  return EMPTY_POSITIONS;
}

export type EntryPlace = "undone" | "present" | "unknown";

/** Where the head sits against this entry; "unknown" when the history no longer names it. */
export function entryPlace(
  history: History | null | undefined,
  entryId: HistoryEntryId,
): EntryPlace {
  if (!history) return "unknown";
  const at = positions(history);
  if (at.size > 0) {
    const entry = at.get(entryId);
    if (entry === undefined) return "unknown";
    // The root head sits before every entry and is never listed.
    const head =
      history.head_id === HISTORY_ROOT_ID ? -1 : at.get(history.head_id);
    if (head === undefined) return "unknown";
    return head < entry ? "undone" : "present";
  }
  const groups = history.groups;
  if (!groups || groups.length === 0) return "unknown";
  const { beforeByAfter } = cachedGroupIndex(groups);
  if (!beforeByAfter.has(entryId)) return "unknown";
  return history.head_id === beforeByAfter.get(entryId) ? "undone" : "present";
}

/** True when the head sits before this entry (Ctrl+Z or History stepped back); Redo or a newer edit makes it false. */
export function entryUndone(
  history: History | null | undefined,
  entryId: HistoryEntryId,
): boolean {
  return entryPlace(history, entryId) === "undone";
}

export function entriesBetween(
  history: History | null | undefined,
  afterId: HistoryEntryId,
  upToId: HistoryEntryId,
): Set<string> {
  const found = new Set<string>();
  if (!history) return found;
  const at = positions(history);
  const from = afterId === HISTORY_ROOT_ID ? -1 : at.get(afterId);
  const to = upToId === HISTORY_ROOT_ID ? -1 : at.get(upToId);
  if (from === undefined || to === undefined) return found;
  for (const [id, index] of at) if (index > from && index <= to) found.add(id);
  return found;
}
