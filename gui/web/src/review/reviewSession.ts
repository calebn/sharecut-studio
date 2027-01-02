import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
} from "react";
import { type DecisionPlan, planDecision, stepUndecided } from "./advance";
import type { ReviewContent } from "./ReviewQueue";
import type { ReviewEntry } from "./reviewItems";
import {
  type ReviewFilter,
  type ReviewIntent,
  type ReviewSort,
  speakersOf,
} from "./reviewQueueModel";

type DecidedEntry = {
  readonly entry: ReviewEntry;
  readonly left: boolean;
};

export type ReviewSession = {
  readonly decided: ReadonlyMap<string, DecidedEntry>;
  readonly selectedId: string | null;
  readonly chosen: boolean;
  readonly filter: ReviewFilter;
  /** The person whose edits show; null for everyone. */
  readonly speaker: string | null;
  readonly sort: ReviewSort;
  readonly looksRight: ReadonlySet<string>;
  /** What each open word is, by row id. A row is named by the word's place, which an edit before it moves. */
  readonly words: ReadonlyMap<string, string>;
};

export type SessionStageProps = ReturnType<typeof useReviewSession>["props"];

export type SessionAction =
  | { type: "select"; id: string | null }
  | { type: "filter"; filter: ReviewFilter }
  | { type: "speaker"; speaker: string | null }
  | { type: "sort"; sort: ReviewSort }
  | { type: "looksRight"; id: string }
  | { type: "engage" }
  | {
      type: "decided";
      plan: DecisionPlan;
      snapshot: readonly ReviewEntry[];
      keepSelection?: boolean;
    }
  | {
      type: "revert";
      ids: readonly string[];
      from?: string | null;
      /** Rows whose looks-right mark goes too, such as cuts a word had freed. */
      hold?: readonly string[];
    }
  | { type: "observed"; open: readonly ReviewEntry[] };

const idOf = (hit: DecidedEntry) => hit.entry.item.id;

/** The word a row is about, whatever its place; undefined for any other row. */
function wordOf({ item, content }: ReviewEntry) {
  const word = content.card.unsure?.editorIdentity;
  return item.id.startsWith("word:") && typeof word === "string"
    ? word
    : undefined;
}

function wordsOf(open: readonly ReviewEntry[], prior: ReviewSession["words"]) {
  const words = new Map<string, string>();
  for (const entry of open) {
    const word = wordOf(entry);
    if (word !== undefined) words.set(entry.item.id, word);
  }
  const same =
    words.size === prior.size &&
    [...words].every(([id, word]) => prior.get(id) === word);
  return same ? prior : words;
}

/** Decided rows whose place another word took keep their mark under a name of their own. */
function renamed(
  decided: Map<string, DecidedEntry>,
  { entry }: DecidedEntry,
): DecidedEntry {
  let id = `${entry.item.id}~`;
  while (decided.has(id)) id += "~";
  return { entry: { ...entry, item: { ...entry.item, id } }, left: true };
}

/** A decided entry overrides its open item unless it left and is open again. */
export function mergeOpen(
  open: readonly ReviewEntry[],
  decided: ReviewSession["decided"],
): ReviewEntry[] {
  const openIds = new Set(open.map((e) => e.item.id));
  return [
    ...open.map((e) => {
      const hit = decided.get(e.item.id);
      return hit && !hit.left ? hit.entry : e;
    }),
    ...[...decided.values()]
      .filter((hit) => !openIds.has(idOf(hit)))
      .map((hit) => hit.entry),
  ];
}

function without<T>(set: ReadonlySet<T>, drop: readonly T[]) {
  if (drop.length === 0 || set.size === 0) return set;
  const dropSet = new Set(drop);
  return new Set([...set].filter((v) => !dropSet.has(v)));
}

function speakerAfterRestore(s: ReviewSession, owner: string | undefined) {
  return owner && s.speaker && owner !== s.speaker ? null : s.speaker;
}

function observe(s: ReviewSession, open: readonly ReviewEntry[]) {
  const openIds = new Set(open.map((e) => e.item.id));
  const words = wordsOf(open, s.words);
  const places = new Map([...words].map(([id, word]) => [word, id]));
  /** The open row a decided one is now, if it is open. */
  const openAs = (hit: DecidedEntry) => {
    const id = idOf(hit);
    const word = wordOf(hit.entry);
    if (word !== undefined && words.get(id) === word) return id;
    const moved = word === undefined ? undefined : places.get(word);
    if (moved !== undefined) return moved;
    const other = word !== undefined && words.has(id);
    return openIds.has(id) && !other ? id : undefined;
  };
  const hits = [...s.decided.values()];
  const back = hits.filter((hit) => hit.left && openAs(hit) !== undefined);
  const backSet = new Set(back);
  const gone = hits.filter((hit) => !hit.left && openAs(hit) !== idOf(hit));
  const candidates = hits.filter((hit) => hit.left);
  candidates.push(...gone);
  const taken = candidates.filter(
    (hit) => !backSet.has(hit) && openIds.has(idOf(hit)),
  );
  const decided = new Map(s.decided);
  for (const hit of back) decided.delete(idOf(hit));
  for (const hit of gone) decided.set(idOf(hit), { ...hit, left: true });
  const was = s.selectedId === null ? undefined : s.words.get(s.selectedId);
  const stays = s.selectedId === null || words.get(s.selectedId) === was;
  let at = (was !== undefined && !stays && places.get(was)) || s.selectedId;
  for (const hit of taken) {
    decided.delete(idOf(hit));
    const kept = renamed(decided, hit);
    decided.set(idOf(kept), kept);
    if (was === undefined && at === idOf(hit)) at = idOf(kept);
  }
  s =
    at === s.selectedId && words === s.words
      ? s
      : { ...s, words, selectedId: at };
  const base =
    back.length || gone.length || taken.length ? { ...s, decided } : s;
  const first = back.find((hit) => hit.entry.item.kind !== "check");
  if (first) {
    const owner = first.entry.item.speaker?.id;
    return {
      ...base,
      // A restored row from someone the filter hides ends the filter, so it is not selected out of sight.
      speaker: speakerAfterRestore(s, owner),
      selectedId: openAs(first) ?? idOf(first),
      looksRight: without(s.looksRight, back.map(idOf)),
    };
  }
  const items = mergeOpen(open, base.decided).map((e) => e.item);
  // A person who has no edits left, or the last two people becoming one, ends the filter.
  const speaker = speakersOf(items).some(
    (chip) => chip.id === s.speaker && chip.open > 0,
  )
    ? s.speaker
    : null;
  const selectedId =
    s.chosen && items.some((i) => i.id === s.selectedId)
      ? s.selectedId
      : stepUndecided(items, null, "forward", s.filter, speaker, s.sort);
  return selectedId === s.selectedId && speaker === s.speaker
    ? base
    : { ...base, selectedId, speaker };
}

export function reviewSession(
  prior: ReviewSession,
  a: SessionAction,
): ReviewSession {
  if (a.type === "observed") return observe(prior, a.open);
  const s = prior.chosen ? prior : { ...prior, chosen: true };
  switch (a.type) {
    case "engage":
      return s;
    case "select":
      return { ...s, selectedId: a.id };
    case "filter":
      return { ...s, filter: a.filter };
    case "speaker":
      return { ...s, speaker: a.speaker };
    case "sort":
      return { ...s, sort: a.sort };
    case "looksRight":
      return { ...s, looksRight: new Set(s.looksRight).add(a.id) };
    case "decided": {
      const decided = new Map(s.decided);
      const snapshotById = new Map<string, ReviewEntry>();
      for (const e of a.snapshot) {
        if (!snapshotById.has(e.item.id)) snapshotById.set(e.item.id, e);
      }
      const resultById = new Map<string, DecisionPlan["items"][number]>();
      for (const i of a.plan.items) {
        if (!resultById.has(i.id)) resultById.set(i.id, i);
      }
      for (const id of a.plan.decidedIds) {
        const entry = snapshotById.get(id);
        const result = resultById.get(id)?.result;
        if (!entry || !result || entry.item.result || decided.has(id)) continue;
        const item = { ...entry.item, result };
        decided.set(id, { entry: { ...entry, item }, left: false });
      }
      return decided.size === s.decided.size
        ? s
        : {
            ...s,
            decided,
            selectedId: a.keepSelection ? s.selectedId : a.plan.selectedId,
          };
    }
    case "revert": {
      const hit = a.ids.filter((id) => s.decided.get(id)?.left === false);
      const hold = a.hold ?? [];
      const firstHit = hit[0];
      if (firstHit === undefined)
        return hold.some((id) => s.looksRight.has(id))
          ? { ...s, looksRight: without(s.looksRight, hold) }
          : s;
      const decided = new Map(s.decided);
      for (const id of hit) decided.delete(id);
      const follow = a.from === undefined || a.from === s.selectedId;
      const owner = follow
        ? s.decided.get(firstHit)?.entry.item.speaker?.id
        : undefined;
      return {
        ...s,
        decided,
        selectedId: follow ? firstHit : s.selectedId,
        speaker: follow ? speakerAfterRestore(s, owner) : s.speaker,
        looksRight: without(s.looksRight, [...hit, ...hold]),
      };
    }
  }
}

const NO_CONTENT: ReviewContent = {
  row: { snippet: "", time: "" },
  card: { title: "", time: "" },
};

export function useReviewSession(
  open: readonly ReviewEntry[],
  init: { selectedId?: string; filter?: ReviewFilter } = {},
) {
  const [s, dispatch] = useReducer(reviewSession, undefined, () => {
    const filter = init.filter ?? "all";
    const items = open.map((e) => e.item);
    return {
      decided: new Map(),
      filter,
      speaker: null,
      sort: "kind",
      looksRight: new Set(),
      words: new Map(),
      chosen: init.selectedId !== undefined,
      selectedId:
        init.selectedId ?? stepUndecided(items, null, "forward", filter),
    } satisfies ReviewSession;
  });
  useEffect(() => dispatch({ type: "observed", open }), [open, s.decided]);
  const claimed = useRef<Set<string>>(new Set());
  useLayoutEffect(() => {
    claimed.current = new Set(s.decided.keys());
  }, [s.decided]);

  /** `from` is the selection the decision moved to; the row takes it back only while it is still there. */
  const revert = useCallback(
    (ids: readonly string[], from?: string | null, hold?: readonly string[]) =>
      dispatch({ type: "revert", ids, from, hold }),
    [],
  );
  const merged = useMemo(() => mergeOpen(open, s.decided), [open, s.decided]);
  const items = useMemo(() => merged.map((e) => e.item), [merged]);
  const content = useMemo(() => {
    const byId = new Map(merged.map((e) => [e.item.id, e.content]));
    return (item: { id: string }) => byId.get(item.id) ?? NO_CONTENT;
  }, [merged]);

  return {
    props: {
      items,
      content,
      selectedId: s.selectedId,
      filter: s.filter,
      speaker: s.speaker,
      sort: s.sort,
      looksRight: s.looksRight,
      onSelect: (id: string | null) => dispatch({ type: "select", id }),
      onFilter: (filter: ReviewFilter) => dispatch({ type: "filter", filter }),
      onSpeaker: (speaker: string | null) =>
        dispatch({ type: "speaker", speaker }),
      onSort: (sort: ReviewSort) => dispatch({ type: "sort", sort }),
      onLooksRight: (id: string) => dispatch({ type: "looksRight", id }),
      onEngage: s.chosen ? undefined : () => dispatch({ type: "engage" }),
    },
    /** `redo` decides the same rows again, for an approval that lands after a wait. */
    decide: ({
      ids,
      result,
      waive,
    }: ReviewIntent): (DecisionPlan & { redo: () => void }) | null => {
      const undecidedIds = new Set<string>();
      const view = items.map((i) => {
        const next =
          claimed.current.has(i.id) && !i.result ? { ...i, result } : i;
        if (!next.result) undecidedIds.add(next.id);
        return next;
      });
      const fresh = ids.filter((id) => undecidedIds.has(id));
      if (fresh.length === 0) return null;
      const plan = planDecision(view, fresh, result, {
        filter: s.filter,
        speaker: s.speaker,
        sort: s.sort,
        waive: !!waive,
      });
      const apply = (keepSelection: boolean) => {
        for (const id of plan.decidedIds) claimed.current.add(id);
        dispatch({ type: "decided", plan, snapshot: merged, keepSelection });
      };
      apply(false);
      return { ...plan, redo: () => apply(true) };
    },
    revert,
  };
}
