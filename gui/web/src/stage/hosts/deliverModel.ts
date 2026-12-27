import type { ClipWord } from "../../stages/deliver/clipTrim";
import type {
  Chapter,
  Clip,
  ReadinessFacts,
} from "../../stages/deliver/deliverLogic";
import type {
  ChapterMarker,
  CombinedUtterance,
  HistoryGroup,
  SocialClipView,
} from "../../types/project";
import type { StageId } from "../../types/stage";
import { chapterSecond } from "../../utils/chapterRules";
import { shownTitle } from "../../utils/clipTitle";

export function chaptersOf(markers: readonly ChapterMarker[]): Chapter[] {
  return markers.map((m, i) => ({ id: `ch-${i}`, at: m.time, title: m.title }));
}

export function clipsOf(clips: readonly SocialClipView[]): Clip[] {
  return clips.map((c) => ({
    id: c.id,
    title: shownTitle(c.title_suggestion),
    start: c.start,
    end: c.end,
    score: c.score,
    approved: c.approved,
  }));
}

/**
 * The words a clip's trim handles snap to, on the timeline clock the clips
 * use: the project transcript's own per-word timings (the forced-aligned ones,
 * never a raw ASR pass). Cut-away, suppressed and ignored words are left out.
 * `undefined` when the transcript has no words, so the handles move freely.
 */
export function clipWordsOf(
  utterances: readonly CombinedUtterance[] | undefined,
): ClipWord[] | undefined {
  const words: ClipWord[] = [];
  for (const utterance of utterances ?? []) {
    for (const w of utterance.words ?? []) {
      if (w.suppressed || w.ignored || w.mappable === false) continue;
      const { timeline_start: start, timeline_end: end } = w;
      if (start == null || end == null) continue;
      if (!Number.isFinite(start) || !Number.isFinite(end) || end < start)
        continue;
      words.push({ text: w.text, start, end });
    }
  }
  return words.length > 0 ? words : undefined;
}

export type ChapterOp =
  | { kind: "add"; at: number; title: string }
  | {
      kind: "update";
      from: { at: number; title: string };
      at: number;
      title: string;
    }
  | { kind: "delete"; at: number; title: string };

type Move = { id: string; at: number; title: string; to: Chapter };

function blockers(placed: readonly Move[], move: Move): Move[] {
  if (chapterSecond(move.at) === chapterSecond(move.to.at)) return [];
  const second = chapterSecond(move.to.at);
  return placed.filter(
    (m) => m.id !== move.id && chapterSecond(m.at) === second,
  );
}

function freeSecond(placed: readonly Move[], moves: readonly Move[]): number {
  const taken = new Set(
    [...placed.map((m) => m.at), ...moves.map((m) => m.to.at)].map(
      chapterSecond,
    ),
  );
  let second = 0;
  while (taken.has(second)) second += 1;
  return second;
}

function orderedUpdates(
  kept: readonly Chapter[],
  next: ReadonlyMap<string, Chapter>,
): ChapterOp[] {
  const placed: Move[] = kept.map((c) => ({ ...c, to: next.get(c.id) ?? c }));
  let moves = placed.filter((m) => m.at !== m.to.at || m.title !== m.to.title);
  const parked = new Set<Move>();
  const ops: ChapterOp[] = [];
  const send = (move: Move, at: number, title: string) => {
    ops.push({
      kind: "update",
      from: { at: move.at, title: move.title },
      at,
      title,
    });
    move.at = at;
    move.title = title;
  };
  const swapping = (move: Move) =>
    blockers(placed, move).every((b) => moves.includes(b));
  while (moves.length > 0) {
    const ready =
      moves.find((m) => blockers(placed, m).length === 0) ??
      moves.find((m) => !swapping(m)) ??
      moves.find((m) => parked.has(m));
    if (ready) {
      send(ready, ready.to.at, ready.to.title);
      moves = moves.filter((m) => m !== ready);
    } else {
      const move = moves[0] as Move;
      parked.add(move);
      send(move, freeSecond(placed, moves), move.title);
    }
  }
  return ops;
}

export function chapterOps(
  base: readonly Chapter[],
  next: readonly Chapter[],
): ChapterOp[] {
  const now = new Map(next.map((c) => [c.id, c]));
  const was = new Set(base.map((c) => c.id));
  const deletes: ChapterOp[] = base
    .filter((c) => !now.has(c.id))
    .map((c) => ({ kind: "delete", at: c.at, title: c.title }));
  const adds: ChapterOp[] = next
    .filter((c) => !was.has(c.id))
    .map((c) => ({ kind: "add", at: c.at, title: c.title }));
  const kept = base.filter((c) => now.has(c.id));
  return [...deletes, ...orderedUpdates(kept, now), ...adds];
}

export type ClipOp =
  | { kind: "trim"; id: string; start: number; end: number }
  | { kind: "details"; id: string; title?: string; approved?: boolean }
  | { kind: "delete"; id: string };

export function clipOps(
  base: readonly Clip[],
  next: readonly Clip[],
): ClipOp[] {
  const now = new Map(next.map((c) => [c.id, c]));
  const ops: ClipOp[] = [];
  for (const c of base) {
    const after = now.get(c.id);
    if (!after) {
      ops.push({ kind: "delete", id: c.id });
      continue;
    }
    if (after.start !== c.start || after.end !== c.end) {
      ops.push({ kind: "trim", id: c.id, start: after.start, end: after.end });
    }
    const title = shownTitle(after.title) !== shownTitle(c.title);
    const approved = after.approved !== c.approved;
    if (title || approved) {
      ops.push({
        kind: "details",
        id: c.id,
        ...(title ? { title: after.title.trim() } : {}),
        ...(approved ? { approved: after.approved } : {}),
      });
    }
  }
  return ops;
}

export type DeliverFactsInput = {
  pendingReviewCount: number;
  appliedEditCount: number;
  comments: readonly { resolved: boolean }[];
  unsureWordsLeft: ReadinessFacts["unsureWordsLeft"];
  mixUpToDate: boolean;
  transcriptOutOfDate?: boolean;
  chapterCount: number;
  removedSeconds: number;
  hasRestorableEdits?: boolean;
  truePeak?: number;
  truePeakLimit?: number;
  truePeakTooLoud?: boolean;
};

export type ExportMasterQcInput = {
  target_true_peak_db?: number | null;
  qc_true_peak_tolerance_db?: number | null;
  measured_true_peak_db?: number | null;
  too_loud?: boolean;
};

/**
 * Align the Readiness peak limit and over-limit status with the active config
 * and the last export's QC measurement so relaxing or tightening
 * ``master.true_peak_db`` after export never reports a stale ``too_loud`` flag
 * against a mismatched limit.
 */
export function deliverPeakFacts(
  configuredLimit: number | undefined,
  masterQc: ExportMasterQcInput | null | undefined,
): Pick<DeliverFactsInput, "truePeak" | "truePeakLimit" | "truePeakTooLoud"> {
  const truePeakLimit =
    configuredLimit ?? masterQc?.target_true_peak_db ?? undefined;
  const truePeak = masterQc?.measured_true_peak_db ?? undefined;
  if (truePeak === undefined) {
    return {
      ...(truePeakLimit !== undefined ? { truePeakLimit } : {}),
    };
  }
  let truePeakTooLoud: boolean | undefined;
  if (
    truePeakLimit === undefined ||
    (masterQc?.target_true_peak_db != null &&
      truePeakLimit === masterQc.target_true_peak_db)
  ) {
    truePeakTooLoud = masterQc?.too_loud;
  } else {
    truePeakTooLoud =
      truePeak > truePeakLimit + (masterQc?.qc_true_peak_tolerance_db ?? 0);
  }
  return {
    truePeak,
    ...(truePeakLimit !== undefined ? { truePeakLimit } : {}),
    ...(truePeakTooLoud !== undefined ? { truePeakTooLoud } : {}),
  };
}

export function deliverFacts(input: DeliverFactsInput): ReadinessFacts {
  return {
    suggestions: {
      decided: input.appliedEditCount,
      total: input.appliedEditCount + input.pendingReviewCount,
    },
    comments: {
      resolved: input.comments.filter((c) => c.resolved).length,
      total: input.comments.length,
    },
    unsureWordsLeft: input.unsureWordsLeft,
    mixUpToDate: input.mixUpToDate,
    ...(input.transcriptOutOfDate ? { transcriptOutOfDate: true } : {}),
    chapters: input.chapterCount,
    editsSaved: input.removedSeconds,
    ...(input.hasRestorableEdits ? { hasRestorableEdits: true } : {}),
    ...(input.truePeak !== undefined ? { truePeak: input.truePeak } : {}),
    ...(input.truePeakLimit !== undefined
      ? { truePeakLimit: input.truePeakLimit }
      : {}),
    ...(input.truePeakTooLoud !== undefined
      ? { truePeakTooLoud: input.truePeakTooLoud }
      : {}),
  };
}

export type FixRoute =
  | { kind: "refreshMix" }
  | {
      kind: "stage";
      stage: StageId;
      section?: "queue";
      target?: string;
      comment?: true;
      inspectRestore?: true;
    };

export function fixRoute(stage: StageId, target?: string): FixRoute {
  if (target === "mix") return { kind: "refreshMix" };
  if (stage === "deliver") {
    return target ? { kind: "stage", stage, target } : { kind: "stage", stage };
  }
  if (stage === "edit" && target === "auto-edits") {
    return { kind: "stage", stage, inspectRestore: true };
  }
  if (stage === "review") {
    if (target === "suggestions" || target === "unsure-words")
      return { kind: "stage", stage, section: "queue" };
    if (target === "comments")
      return { kind: "stage", stage, section: "queue", comment: true };
  }
  return { kind: "stage", stage };
}

export function sameChapters(a: readonly Chapter[], b: readonly Chapter[]) {
  return (
    a.length === b.length &&
    a.every((c, i) => c.at === b[i]?.at && c.title === b[i]?.title)
  );
}

/** Whether two lists hold the same clips as the document saves them: id, bounds, title and approval. */
export function sameClips(a: readonly Clip[], b: readonly Clip[]) {
  return (
    a.length === b.length &&
    a.every(
      (c, i) =>
        c.id === b[i]?.id &&
        c.start === b[i]?.start &&
        c.end === b[i]?.end &&
        c.approved === b[i]?.approved &&
        shownTitle(c.title) === shownTitle(b[i]?.title),
    )
  );
}

const NON_EDIT_HEAD_OPS = new Set(["render_preview", "set_deliver_skip"]);

export function editHeadOf(history: {
  head_id: string;
  groups: readonly Pick<
    HistoryGroup,
    "operation" | "id" | "before_id" | "after_id"
  >[];
}): string | undefined {
  if (history.groups.length === 0 && history.head_id !== "root")
    return undefined;
  let latest: string | null = null;
  for (const group of history.groups) {
    const isEditOp = !NON_EDIT_HEAD_OPS.has(group.operation ?? "");
    const entries =
      group.id !== undefined
        ? [{ id: group.id, edit: isEditOp }]
        : [
            ...(group.before_id === undefined
              ? []
              : [{ id: group.before_id, edit: true }]),
            ...(group.after_id === undefined
              ? []
              : [
                  {
                    id: group.after_id,
                    edit: isEditOp,
                  },
                ]),
          ];
    for (const entry of entries) {
      if (entry.edit) latest = entry.id;
      if (entry.id === history.head_id) return latest ?? history.head_id;
    }
  }
  return history.head_id;
}
