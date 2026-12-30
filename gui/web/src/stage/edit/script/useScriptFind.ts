import { type RefObject, useEffect, useMemo, useRef, useState } from "react";
import {
  previewTranscriptReplacement,
  replaceTranscriptMatches,
  replyHistoryHead,
} from "../../../api";
import { makeRangeTarget, markScriptRange } from "../../../edit/rangeSelection";
import {
  findSelectionEnd,
  sameSelectionWord,
  selectionEndOf,
} from "../../../edit/selectionFollow";
import type { FindBarHandle } from "../../../stages/edit/FindBar";
import {
  findCountText,
  findMatches,
  replacementChanges,
} from "../../../stages/edit/findMatches";
import { useDawStore } from "../../../state/dawStore";
import type { FindHit } from "../../../system/scriptPieces";
import type { ProjectView } from "../../../types/project";
import { toastCopy } from "../../../utils/toastCatalog";
import { useStableCallback } from "../../../utils/useStableCallback";
import { cutHits } from "./cutHits";
import type { ScriptModel } from "./scriptModel";
import { selectionModelOf } from "./scriptSelectionModel";
import { selectTranscriptLoading } from "./useScriptStatus";

export type ScriptFindState = {
  query: string;
  caseSensitive: boolean;
  replaceOpen: boolean;
  replaceText: string;
};

export type ScriptFind = ScriptFindState & {
  /** Whether the bar shows: the store's find flag, which `transcript.findReplace` toggles. */
  open: boolean;
  matches: readonly FindHit[];
  /** The current hit, or -1 when there is none. */
  current: number;
  /** What the pane's live region says about the search; undefined while the bar is closed. */
  status: string | undefined;
  /** Counts the steps to a match, so a repeated status ("1 of 1") is announced again. */
  statusKey: number;
  openBar: () => void;
  closeBar: () => void;
  setQuery: (query: string) => void;
  setCaseSensitive: (on: boolean) => void;
  setReplaceOpen: (open: boolean) => void;
  setReplaceText: (text: string) => void;
  next: () => void;
  previous: () => void;
  selectAll: () => void;
  cutAll: () => Promise<void>;
  replaceOneReason: string | undefined;
  replaceOne: () => Promise<void>;
  replaceAll: () => Promise<number>;
};

/** The current hit, or with none left the place in the text to go on from: `at`, a word. */
type FindPlace = { model: ScriptModel; hit: FindHit | null; at: number };

/** The server may join the words of a match with spaces or as they are read. */
const withoutSpaces = (text: string) => text.replace(/\s+/g, "");

/** Where the word at *from.at*, or else the next one left, is in *model* after an edit. */
function placeAfterEdit(from: FindPlace, model: ScriptModel): number {
  const before = selectionModelOf(from.model);
  const after = selectionModelOf(model);
  const same = (a: number, b: number) => sameSelectionWord(before, a, after, b);
  let head = 0;
  while (head < from.at && head < after.words.length && same(head, head))
    head += 1;
  if (head === from.at) return head;
  // Words before it changed too: count from the end, if everything after it is still there.
  const shift = after.words.length - before.words.length;
  let tail = before.words.length - 1;
  while (tail > from.at && tail + shift >= 0 && same(tail, tail + shift))
    tail -= 1;
  return tail === from.at ? Math.max(head, from.at + 1 + shift) : head;
}

function findCurrent(
  remembered: FindPlace | null,
  model: ScriptModel,
  matches: readonly FindHit[],
): number {
  if (!remembered?.hit || matches.length === 0) return -1;
  const indices = remembered.hit.indices;
  if (remembered.model === model)
    return matches.findIndex((hit) => hit.indices[0] === indices[0]);

  const before = selectionModelOf(remembered.model);
  const after = selectionModelOf(model);
  const first = selectionEndOf(before, indices[0]);
  if (!first) return -1;
  const followed = findSelectionEnd(after, first);
  if (followed.kind !== "at") return -1;
  return matches.findIndex(
    (hit) =>
      hit.indices[0] === followed.index &&
      hit.indices.length === indices.length &&
      hit.indices.every((index, at) =>
        sameSelectionWord(before, indices[at]!, after, index),
      ),
  );
}

/**
 * Find over the whole transcript (the model's turns, not the window), the
 * hits the pane highlights, and the host's Replace and Replace all through the
 * backend's preview and its token. Both are queued when the host is offline, so
 * a queued toast never carries a count.
 */
export function useScriptFind(
  model: ScriptModel,
  bar: RefObject<FindBarHandle | null>,
  scrollTo: (index: number, block?: ScrollLogicalPosition) => boolean,
  say: (message: string) => void,
): ScriptFind {
  const open = useDawStore((s) => s.chrome.transcriptFindReplaceOpen);
  const loading = useDawStore(selectTranscriptLoading);
  const [state, setState] = useState<ScriptFindState>({
    query: "",
    caseSensitive: false,
    replaceOpen: false,
    replaceText: "",
  });
  const [selected, setSelected] = useState<FindPlace | null>(null);
  const [stepped, setStepped] = useState(0);
  const { query, caseSensitive, replaceText } = state;
  const matches = useMemo(
    () => (open ? findMatches(model.turns, query, caseSensitive) : []),
    [open, model.turns, query, caseSensitive],
  );
  const current = useMemo(
    () => findCurrent(selected, model, matches),
    [selected, model, matches],
  );
  useEffect(() => {
    if (!open || loading || !selected || selected.model === model) return;
    const hit = matches[current] ?? null;
    const at = hit?.indices[0] ?? placeAfterEdit(selected, model);
    setSelected({ model, hit, at });
  }, [current, loading, matches, model, open, selected]);

  const replaceBusy = useRef(false);
  const go = (list: readonly FindHit[], to: number) => {
    const hit = list[to];
    setSelected(hit ? { model, hit, at: hit.indices[0] } : null);
    if (!hit) return;
    // The reader has moved to the match, so Select no longer names what they see.
    useDawStore.getState().setTappedWord(null);
    scrollTo(hit.indices[0], "center");
  };
  const edit = (patch: Partial<ScriptFindState>) => {
    const next = { ...state, ...patch };
    setState(next);
    replaceBusy.current = false;
    if ("query" in patch || "caseSensitive" in patch) {
      go(findMatches(model.turns, next.query, next.caseSensitive), 0);
    }
  };

  const openBar = useStableCallback(() => {
    if (open) bar.current?.focus();
    else useDawStore.getState().setTranscriptFindReplaceOpen(true);
  });
  const closeBar = useStableCallback(() =>
    useDawStore.getState().setTranscriptFindReplaceOpen(false),
  );
  const step = (by: number) => {
    if (matches.length === 0) return;
    setStepped((n) => n + 1);
    if (current < 0) {
      const next = selected
        ? matches.findIndex((hit) => hit.indices[0] >= selected.at)
        : 0;
      const from = next < 0 ? matches.length : next;
      return go(
        matches,
        (by > 0 ? from : from - 1 + matches.length) % matches.length,
      );
    }
    go(matches, (current + by + matches.length) % matches.length);
  };

  const selectAll = () => {
    const { project, projectPath, setSelection } = useDawStore.getState();
    const spans: { start: number; end: number }[] = [];
    const trackIds = new Set<string>();
    for (const hit of matches) {
      for (const index of hit.indices) {
        const time = model.timeOf(index);
        if (time) spans.push(time);
        const ref = model.refs[index];
        if (ref) trackIds.add(ref.trackId);
      }
    }
    const target = project
      ? makeRangeTarget(project, spans, [...trackIds])
      : null;
    if (!target) return;
    const taken = { kind: "range", target } as const;
    markScriptRange(taken, projectPath);
    setSelection(taken, { shownOn: ["script"] });
    say(
      `${matches.length} ${matches.length === 1 ? "match" : "matches"} selected`,
    );
  };

  const cutAll = () => cutHits(model, matches);

  const refsOf = (hit: FindHit | undefined) => {
    const refs = (hit?.indices ?? []).map((index) => model.refs[index]);
    const first = refs[0];
    const last = refs[refs.length - 1];
    if (!first || !last || first.wordIndex === null || last.wordIndex === null)
      return null;
    return { first, last, from: hit?.indices[0] ?? 0 };
  };
  const replaceOneReason =
    current >= 0 && refsOf(matches[current]) === null
      ? "This match has no saved word position yet. Use Replace all."
      : undefined;

  const transcript = useDawStore((s) => s.project?.transcript);
  const pendingAdvance = useRef<{
    transcript: ProjectView["transcript"] | undefined;
    from: number;
    to: number;
  } | null>(null);
  const advance = useStableCallback(() => {
    const job = pendingAdvance.current;
    if (!job || job.transcript === transcript) return;
    pendingAdvance.current = null;
    replaceBusy.current = false;
    if (matches.length === 0) return;
    const to = matches.findIndex((hit) => hit.indices[0] >= job.to);
    if (to !== -1) return go(matches, to);
    const before = matches.findLastIndex((hit) => hit.indices[0] < job.from);
    go(matches, before);
  });
  useEffect(advance, [transcript, advance]);

  const replaceOne = async () => {
    if (replaceBusy.current) return;
    const hit = matches[current];
    const where = refsOf(hit);
    if (!hit || !where)
      throw new Error(replaceOneReason ?? "Choose a match to replace.");
    if (replacementChanges(model.turns, [hit], query, replaceText).length === 0)
      throw new Error("That match already reads this way.");
    const { projectPath, announceStatus } = useDawStore.getState();
    const options = {
      search: query,
      replacement: replaceText,
      match_case: caseSensitive,
    };
    const shown = model.turns
      .flatMap((turn) => turn.words)
      .filter((word) => hit.indices.includes(word.index))
      .map((word) => word.text)
      .join(" ");
    replaceBusy.current = true;
    let preview: Awaited<ReturnType<typeof previewTranscriptReplacement>>;
    try {
      preview = await previewTranscriptReplacement(projectPath, options);
    } catch (error) {
      replaceBusy.current = false;
      throw error;
    }
    const only = preview.matches.findIndex(
      (match) =>
        match.track_id === where.first.trackId &&
        (match.source_id ?? null) === where.first.sourceId &&
        match.start_word_index === where.first.wordIndex &&
        match.end_word_index === where.last.wordIndex &&
        match.start === model.starts[where.from] &&
        withoutSpaces(match.before) === withoutSpaces(shown),
    );
    if (only < 0) {
      replaceBusy.current = false;
      throw new Error("That match changed. Find it again.");
    }
    const added = replaceText.split(/\s+/).filter(Boolean).length;
    pendingAdvance.current = {
      transcript,
      from: where.from,
      to: where.from + added,
    };
    try {
      const result = await replaceTranscriptMatches(
        projectPath,
        options,
        preview.preview_token,
        only,
      );
      if (result.queued) {
        pendingAdvance.current = null;
        replaceBusy.current = false;
        announceStatus(toastCopy("script.replaceQueued"));
        return;
      }
      announceStatus(toastCopy("script.replacedOne"), {
        undo: replyHistoryHead(result),
      });
    } catch (error) {
      pendingAdvance.current = null;
      replaceBusy.current = false;
      throw error;
    }
  };

  const replaceAll = async () => {
    const { projectPath, announceStatus } = useDawStore.getState();
    const options = {
      search: query,
      replacement: replaceText,
      match_case: caseSensitive,
    };
    const preview = await previewTranscriptReplacement(projectPath, options);
    if (preview.count === 0) throw new Error("No words to replace.");
    const result = await replaceTranscriptMatches(
      projectPath,
      options,
      preview.preview_token,
    );
    // The result may be queued, with no count to give, so the toast carries none.
    if (result.queued) announceStatus(toastCopy("script.replaceQueued"));
    else
      announceStatus(toastCopy("script.replacedAll"), {
        undo: replyHistoryHead(result),
      });
    return preview.count;
  };

  return {
    ...state,
    open,
    matches,
    current,
    status: open ? findCountText(query, matches.length, current) : undefined,
    statusKey: stepped,
    openBar,
    closeBar,
    setQuery: (value) => edit({ query: value }),
    setCaseSensitive: (on) => edit({ caseSensitive: on }),
    setReplaceOpen: (value) => edit({ replaceOpen: value }),
    setReplaceText: (value) => edit({ replaceText: value }),
    next: () => step(1),
    previous: () => step(-1),
    selectAll,
    cutAll,
    replaceOneReason,
    replaceOne,
    replaceAll,
  };
}
