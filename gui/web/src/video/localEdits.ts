import type { ProgramView } from "../types/project.generated";

/**
 * Values shown over what the Program holds until they are saved. Those sent while
 * offline show until the Program next changes, so a later Undo is never hidden.
 */
export type LocalEdits<T> = {
  readonly values: Partial<T>;
  readonly queued?: {
    readonly values: Partial<T>;
    readonly over: ProgramView;
  };
};
export type EditsByKey<T> = Readonly<Record<string, LocalEdits<T>>>;

export function shownEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  program: ProgramView | null,
): Partial<T> {
  const own = ownGet(edits, key);
  return { ...liveQueued(own, program)?.values, ...own?.values };
}

export function liveQueued<T>(
  own: LocalEdits<T> | undefined,
  program: ProgramView | null,
): LocalEdits<T>["queued"] {
  return own?.queued?.over === program ? own.queued : undefined;
}

/**
 * Lays a change over `saved` and any queued values; a value back at theirs follows
 * the project again.
 */
export function editOver<T extends object>(
  edits: EditsByKey<T>,
  key: string,
  program: ProgramView | null,
  saved: T,
  change: (cur: T) => Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  const queued = liveQueued(own, program);
  const base = { ...saved, ...queued?.values };
  const next = { ...own?.values, ...change({ ...base, ...own?.values }) };
  const values = Object.fromEntries(
    Object.entries(next).filter(
      ([field, value]) => base[field as keyof T] !== value,
    ),
  ) as Partial<T>;
  return { ...edits, [key]: { values, ...(queued ? { queued } : {}) } };
}

/** Shows `values` even where they match the project, as a save now running may change it. */
export function holdEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  values: Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  return { ...edits, [key]: { ...own, values: { ...own?.values, ...values } } };
}

/** `sent` waits offline as `values`: they show until the Program changes from `over`. */
export function queueSentEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  sent: Partial<T>,
  queued: { readonly values: Partial<T>; readonly over: ProgramView },
): EditsByKey<T> {
  const values = ownGet(dropSentEdits(edits, key, sent), key)?.values ?? {};
  return { ...edits, [key]: { values, queued } };
}

function valuesWithout<T>(own: LocalEdits<T>, sent: Partial<T>): Partial<T> {
  return Object.fromEntries(
    Object.entries(own.values).filter(
      ([field, value]) => sent[field as keyof T] !== value,
    ),
  ) as Partial<T>;
}

/** What stays local after `sent` reached the server: only values changed since. */
export function dropSentEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  sent: Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  if (!own) return edits;
  const left = valuesWithout(own, sent);
  return Object.keys(left).length > 0
    ? { ...edits, [key]: { values: left } }
    : omitRecordKey(edits, key);
}

/** Puts back `sent`, which was not saved. What waits offline still shows. */
export function takeBackEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  sent: Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  return own?.queued
    ? { ...edits, [key]: { ...own, values: valuesWithout(own, sent) } }
    : dropSentEdits(edits, key, sent);
}

export function omitRecordKey<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): Readonly<Record<string, V>> {
  const next: Record<string, V> = {};
  for (const [entryKey, value] of Object.entries(record)) {
    if (entryKey !== key) {
      next[entryKey] = value;
    }
  }
  return next;
}

export function ownGet<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): V | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}
