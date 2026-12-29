import { loadDocumentState } from "../api/project";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { flushInbound } from "../sync/inboundQueue";
import {
  type CommentReply,
  type CommentTimeMention,
  historyEditChanged,
  type ProjectView,
  type TimelineComment,
} from "../types/project";
import { isGuestAudience } from "../utils/can";
import {
  activateDocumentScope,
  type DocumentScope,
  documentAuthority,
  documentScope,
  isCurrentDocumentScope,
} from "./authorityState";
import {
  currentDocumentSeq,
  noteDocumentFile,
  noteDocumentSeq,
} from "./cursor";
import { scheduleTranscriptDetailHydrate } from "./hydrateTranscriptDetail";
import {
  clearPreviewDraft,
  finishDocumentDraft,
  finishTrimDraftsHeldBy,
  holdDocumentDraftUntil,
  overlayDocumentDrafts,
  releaseHeldDrafts,
  setPreviewDraft,
} from "./pendingDrafts";
import { applyProjectionDelta, parseProjectionDelta } from "./projectionDelta";
import {
  type DocumentSnapshot,
  projectFromDocumentSnapshot,
  snapshotFromResult,
  utteranceSourceKey,
} from "./projectPatch";
import { reuseByKey, sameItems } from "./reuseUnchanged";
import {
  applyWordsOp,
  factsByRev,
  type HeldFacts,
  seatTranscript,
  seatWords,
} from "./seatWords";
import { settledTranscriptOf, transcriptGrantOf } from "./shownTranscript";
import {
  sameRow,
  sameRowHeader,
  transcriptRowHeader,
} from "./transcriptRowHeader";

let recovery: {
  scope: DocumentScope;
  promise: Promise<ProjectView | null>;
} | null = null;
export function pendingDocumentRecovery(
  scope: DocumentScope,
): Promise<ProjectView | null> | null {
  return recovery &&
    isCurrentDocumentScope(scope) &&
    isCurrentDocumentScope(recovery.scope)
    ? recovery.promise
    : null;
}
const localOriginProjects = new WeakSet<ProjectView>();

/** True when `project` was produced by this tab's own preview, draft, or command reply. */
export function isLocalOriginProject(project: ProjectView | null): boolean {
  return project !== null && localOriginProjects.has(project);
}

function show(project: ProjectView, localOrigin = false): ProjectView {
  if (localOrigin) localOriginProjects.add(project);
  const displayed = overlayDocumentDrafts(project);
  if (localOrigin || localOriginProjects.has(project)) {
    localOriginProjects.add(displayed);
  }
  useDawStore.getState().setProject(displayed);
  return displayed;
}
/**
 * Show the displayed project again with every pending draft laid over it. Unlike
 * `refreshDocumentDisplay`, it starts from what is displayed (the edit basis),
 * so data a sequenced snapshot never stored (returned comments, action results)
 * stays.
 */
export function redisplayDrafts(): void {
  const basis = useDawStore.getState().projectEditBasis();
  if (basis) show(basis, true);
}
/**
 * Hold `held` over the latest project until `endPreview(key, owner)`, and show
 * `now` applied to what is displayed (which may already carry an earlier step).
 * When newer data no longer satisfies `unchanged`, show that data instead: the
 * held preview applies to nothing there.
 */
export function showPreview(
  key: string,
  owner: symbol,
  held: (project: ProjectView) => ProjectView,
  now: (project: ProjectView) => ProjectView,
  unchanged: (underlying: ProjectView) => boolean,
): void {
  setPreviewDraft(key, owner, held);
  if (
    documentAuthority.project &&
    documentAuthority.path === useDawStore.getState().projectPath &&
    !unchanged(overlayDocumentDrafts(documentAuthority.project, false))
  ) {
    refreshDocumentDisplay();
    return;
  }
  const basis = useDawStore.getState().projectEditBasis();
  if (basis) show(now(basis), true);
}
/** Drop a preview that newer authoritative data has outdated; show that data. */
export function supersedePreview(key: string, owner: symbol): void {
  if (clearPreviewDraft(key, owner)) refreshDocumentDisplay();
}
/**
 * Drop the preview. With `revert`, also show the displayed project with that
 * change undone (a rolled-back preview); without it the value stays shown (a
 * saved one, held by its command's draft while queued).
 */
export function endPreview(
  key: string,
  owner: symbol,
  revert?: (project: ProjectView) => ProjectView,
): void {
  if (!clearPreviewDraft(key, owner) || !revert) return;
  const basis = useDawStore.getState().projectEditBasis();
  if (basis) show(revert(basis), true);
}
export function refreshDocumentDisplay(localOrigin = false): void {
  if (
    documentAuthority.project &&
    documentAuthority.path === useDawStore.getState().projectPath
  )
    show(documentAuthority.project, localOrigin);
}
export function recoverDocument(
  minimum = currentDocumentSeq(),
  scope = documentScope(),
): Promise<ProjectView | null> {
  if (!isCurrentDocumentScope(scope) || !scope.path)
    return Promise.resolve(null);
  const current = documentAuthority.phase;
  documentAuthority.phase = {
    kind: "recovering",
    minimum: Math.max(
      minimum,
      current.kind === "recovering" ? current.minimum : currentDocumentSeq(),
    ),
  };
  if (recovery && isCurrentDocumentScope(recovery.scope))
    return recovery.promise;
  const signal = documentAuthority.abort.signal;
  const promise = (async () => {
    while (isCurrentDocumentScope(scope) && !signal.aborted) {
      const snap = await loadDocumentState(
        scope.path,
        isShareProjectKey(scope.path) ? "shell" : "full",
        signal,
      );
      if (!isCurrentDocumentScope(scope)) return null;
      const phase = documentAuthority.phase;
      if (phase.kind !== "recovering") return useDawStore.getState().project;
      if (!snap.resync && Number(snap.server_seq) >= phase.minimum)
        return applyDocumentSnapshot(snap, { scope });
      await new Promise((resolve) => window.setTimeout(resolve, 100));
    }
    return null;
  })();
  recovery = { scope, promise };
  void promise
    .catch(() => undefined)
    .finally(() => {
      if (recovery?.promise === promise) recovery = null;
    });
  return promise;
}
function invalidate(minimum: number, scope: DocumentScope): ProjectView | null {
  void recoverDocument(minimum, scope).catch(() => undefined);
  return useDawStore.getState().project;
}

function incompleteTranscriptHeadersChanged(
  previous: ProjectView | null,
  next: ProjectView,
): boolean {
  return (
    previous?.meta.hydration?.transcript_words === false &&
    next.meta.hydration?.transcript_words === false &&
    !sameItems(
      previous.transcript?.utterances ?? [],
      next.transcript?.utterances ?? [],
      (a, b) => a === b || sameRowHeader(a, b),
    )
  );
}

/** The project with the words taken off its rows, as the wire holds them. */
function rowHeaders(project: ProjectView): ProjectView {
  if (!project.transcript) return project;
  return {
    ...project,
    transcript: {
      ...project.transcript,
      utterances: project.transcript.utterances.map(transcriptRowHeader),
    },
  };
}

function shellBasis(project: ProjectView): ProjectView {
  if (!project.transcript) return project;
  return {
    ...rowHeaders(project),
    meta: {
      ...project.meta,
      hydration: { ...project.meta.hydration, transcript_words: false },
    },
  };
}

/** `hydration` says what this page holds; a host delta's meta says what a full load would. */
function withHeldHydration(
  next: ProjectView,
  previous: ProjectView,
  wordsSeated: boolean,
): ProjectView {
  const held = previous.meta.hydration;
  const gained = wordsSeated && held?.transcript_words === false;
  if (next.meta === previous.meta && !gained) return next;
  const hydration = gained ? { ...held, transcript_words: true } : held;
  return { ...next, meta: { ...next.meta, hydration } };
}

const HELD_REVS = 16;

/** The newest facts and the ones they replaced: an Undo goes back to a `rev` without resending it. */
function keepFacts(held: HeldFacts, now: HeldFacts): HeldFacts {
  const older = [...held].filter(([rev]) => !now.has(rev));
  return new Map([...older, ...now].slice(-Math.max(HELD_REVS, now.size)));
}

/** Words arrive once per recording; this puts them on a snapshot's rows. */
function seatSnapshot(snap: DocumentSnapshot): {
  snap: DocumentSnapshot;
  facts: HeldFacts | null;
} {
  let facts: HeldFacts | null = null;
  const seat = <T extends Partial<ProjectView>>(view: T | undefined) => {
    if (!view?.transcript) return view;
    const seated = seatTranscript(view.transcript);
    facts = seated.facts ?? facts;
    return { ...view, transcript: seated.transcript } as T;
  };
  const project = seat(snap.project);
  const patch = seat(snap.patch);
  return {
    snap: {
      ...snap,
      ...(project ? { project } : {}),
      ...(patch ? { patch } : {}),
    },
    facts,
  };
}

export function applyDocumentSnapshot(
  snap: DocumentSnapshot,
  opts?: {
    force?: boolean;
    commandClientId?: string;
    commandType?: string;
    scope?: DocumentScope;
    hydrationSeq?: number;
    localOrigin?: boolean;
  },
): ProjectView | null {
  const scope =
    opts?.scope ?? activateDocumentScope(useDawStore.getState().projectPath);
  if (
    !isCurrentDocumentScope(scope) ||
    (scope.path && useDawStore.getState().projectPath !== scope.path)
  )
    return useDawStore.getState().project;
  if (snap.server_seq === undefined) {
    const next = projectFromDocumentSnapshot(
      useDawStore.getState().projectEditBasis(),
      snap,
    );
    return next ? show(next, opts?.localOrigin) : null;
  }
  const seq = snap.server_seq;
  if (!Number.isSafeInteger(seq) || seq < 0)
    return invalidate(currentDocumentSeq(), scope);
  if (seq < currentDocumentSeq()) return useDawStore.getState().project;
  if (
    opts?.hydrationSeq !== undefined &&
    (opts.hydrationSeq !== currentDocumentSeq() || seq !== opts.hydrationSeq)
  )
    return useDawStore.getState().project;
  if (snap.resync) return invalidate(seq, scope);
  if (
    opts?.hydrationSeq !== undefined &&
    snap.state_token !== documentAuthority.token
  )
    return invalidate(seq, scope);
  const previous = documentAuthority.project;
  let next: ProjectView | null;
  let facts: HeldFacts | null = null;
  if (snap.delta !== undefined) {
    if (
      seq <= currentDocumentSeq() &&
      documentAuthority.phase.kind !== "starting"
    )
      return useDawStore.getState().project;
    try {
      const delta = parseProjectionDelta(snap.delta);
      if (
        documentAuthority.phase.kind !== "ready" ||
        !previous ||
        delta.base_seq !== currentDocumentSeq() ||
        delta.base_token !== documentAuthority.token ||
        seq !== delta.base_seq + 1
      )
        return invalidate(seq, scope);
      if (
        snap.file_before &&
        documentAuthority.file &&
        (snap.file_before.mtime_ns !== documentAuthority.file.mtime_ns ||
          snap.file_before.size !== documentAuthority.file.size)
      )
        return invalidate(seq, scope);
      // Guest deltas diff word-free views, so they apply to a word-free basis.
      const wordFree = isGuestAudience(delta.audience);
      const wordsOpMissing =
        !delta.words &&
        !wordFree &&
        delta.operations.some((op) => op.section === "utterances");
      if ((delta.words && wordFree) || wordsOpMissing)
        return invalidate(seq, scope);
      const basis = wordFree
        ? shellBasis(previous)
        : delta.words
          ? rowHeaders(previous)
          : previous;
      let project = applyProjectionDelta(basis, delta);
      if (!wordFree)
        project = withHeldHydration(project, previous, Boolean(delta.words));
      if (delta.words) {
        const words = applyWordsOp(documentAuthority.wordFacts, delta.words);
        if (!project.transcript) return invalidate(seq, scope);
        project = {
          ...project,
          transcript: {
            ...project.transcript,
            utterances: reuseByKey(
              previous.transcript?.utterances ?? [],
              seatWords(project.transcript.utterances, words),
              utteranceSourceKey,
              sameRow,
            ),
          },
        };
        facts = factsByRev(words);
      }
      next = projectFromDocumentSnapshot(previous, {
        project,
        history: snap.history,
      });
    } catch {
      return invalidate(seq, scope);
    }
  } else {
    const phase = documentAuthority.phase;
    if (phase.kind === "recovering" && seq < phase.minimum)
      return useDawStore.getState().project;
    const chainedComments =
      phase.kind === "ready" &&
      seq === currentDocumentSeq() + 1 &&
      snap.comments !== undefined &&
      snap.state_token !== undefined &&
      snap.file !== undefined &&
      snap.file_before !== undefined &&
      documentAuthority.file !== null &&
      snap.file_before.mtime_ns === documentAuthority.file.mtime_ns &&
      snap.file_before.size === documentAuthority.file.size;
    if (
      !snap.project &&
      (phase.kind !== "ready" ||
        (seq !== currentDocumentSeq() && !chainedComments))
    )
      return invalidate(seq, scope);
    let seated: ReturnType<typeof seatSnapshot>;
    try {
      seated = seatSnapshot(snap);
    } catch (error) {
      const loading =
        phase.kind !== "ready" || opts?.hydrationSeq !== undefined;
      if (loading) throw error;
      return invalidate(seq, scope);
    }
    facts = seated.facts;
    next = projectFromDocumentSnapshot(previous, seated.snap);
  }
  if (!next) return invalidate(seq, scope);
  const token = snap.state_token ?? null;
  if (isShareProjectKey(scope.path)) {
    if (
      seq === currentDocumentSeq() &&
      token !== documentAuthority.token &&
      incompleteTranscriptHeadersChanged(previous, next)
    )
      documentAuthority.transcriptStallRevision += 1;
    documentAuthority.settled =
      settledTranscriptOf(
        next,
        transcriptGrantOf(useDawStore.getState()),
        documentAuthority.settled,
      ) ?? documentAuthority.settled;
  }
  const headChanged =
    previous !== null && historyEditChanged(previous.history, next.history);
  if (headChanged) documentAuthority.editHeadChangeSeq = seq;
  const passiveCacheMetadata =
    previous !== null &&
    documentAuthority.phase.kind === "ready" &&
    seq === currentDocumentSeq() + 1 &&
    opts?.commandType === "SystemMutation" &&
    (opts.commandClientId === "system:proxy" ||
      opts.commandClientId === "system:review_media") &&
    !headChanged;
  if (passiveCacheMetadata) documentAuthority.cacheMetadataSaves += 1;
  documentAuthority.token = token;
  documentAuthority.project = next;
  if (facts && !isShareProjectKey(scope.path))
    documentAuthority.wordFacts = keepFacts(documentAuthority.wordFacts, facts);
  documentAuthority.phase = { kind: "ready" };
  noteDocumentSeq(seq);
  releaseHeldDrafts(seq);
  finishTrimDraftsHeldBy(next);
  noteDocumentFile(snap);
  if (!passiveCacheMetadata) {
    documentAuthority.nonCacheToken = token;
    documentAuthority.nonCacheFile = documentAuthority.file;
  }
  const displayed = show(next, opts?.localOrigin);
  scheduleTranscriptDetailHydrate(next);
  return displayed;
}

export async function refreshDocumentProject(
  path: string,
  phase: "shell" | "full" = "shell",
): Promise<ProjectView> {
  if (useDawStore.getState().projectPath !== path)
    throw new Error("Project changed during refresh");
  const scope = activateDocumentScope(path);
  const snap = await loadDocumentState(path, phase);
  if (!isCurrentDocumentScope(scope))
    throw new Error("Project changed during refresh");
  const project = applyDocumentSnapshot(snap, { scope });
  if (!project) throw new Error("Document refresh has no project");
  return project;
}

export function mergeReturnedComment(comment: TimelineComment): void {
  const previous = useDawStore.getState().projectEditBasis();
  if (!previous) return;
  const comments = [...previous.comments];
  const index = comments.findIndex((value) => value.id === comment.id);
  if (index < 0) comments.push(comment);
  else comments[index] = comment;
  applyDocumentSnapshot({ comments }, { force: true });
}
export function mergeReturnedReply(
  commentId: string,
  reply: CommentReply,
  timeMentions: readonly CommentTimeMention[] = [],
): void {
  const previous = useDawStore.getState().projectEditBasis();
  if (!previous) return;
  applyDocumentSnapshot(
    {
      comments: previous.comments.map((comment) => {
        if (comment.id !== commentId) return comment;
        const already = comment.replies.some((item) => item.id === reply.id);
        const existingMentions = comment.time_mentions ?? [];
        const newMentions = timeMentions.filter(
          (m) =>
            !existingMentions.some(
              (em) =>
                (em.reply_id ?? null) === (m.reply_id ?? null) &&
                em.char_start === m.char_start &&
                em.char_end === m.char_end,
            ),
        );
        if (already && newMentions.length === 0) return comment;
        return {
          ...comment,
          ...(already ? {} : { replies: [...comment.replies, reply] }),
          ...(newMentions.length > 0
            ? { time_mentions: [...existingMentions, ...newMentions] }
            : {}),
        };
      }),
    },
    { force: true },
  );
}
export function mergeGuestActionDone(
  commentId: string,
  actionId: string,
  done: boolean,
): void {
  const previous = useDawStore.getState().projectEditBasis();
  if (!previous) return;
  applyDocumentSnapshot(
    {
      comments: previous.comments.map((comment) =>
        comment.id !== commentId
          ? comment
          : {
              ...comment,
              action_items: comment.action_items.map((action) =>
                action.id === actionId ? { ...action, done } : action,
              ),
            },
      ),
    },
    { force: true },
  );
}
export function applyDocumentResult(
  result: Record<string, unknown>,
  scope?: DocumentScope,
): ProjectView | null {
  flushInbound();
  if (scope && !isCurrentDocumentScope(scope))
    return useDawStore.getState().project;
  const command = result.command;
  const commandId =
    command &&
    typeof command === "object" &&
    "command_id" in command &&
    typeof command.command_id === "string"
      ? command.command_id
      : null;
  const snap = snapshotFromResult(result);
  const next = snap
    ? applyDocumentSnapshot(snap, { scope, localOrigin: true })
    : useDawStore.getState().project;
  if (commandId) retireCommandDraft(commandId, snap?.server_seq);
  if (!snap) return next;
  refreshDocumentDisplay(true);
  return next;
}
/** A snapshot dropped during recovery must not retire its draft: the stale authority would repaint. */
export function retireCommandDraft(commandId: string, seq?: number): void {
  if (seq !== undefined && currentDocumentSeq() < seq)
    holdDocumentDraftUntil(commandId, seq);
  else finishDocumentDraft(commandId);
}
export { currentDocumentSeq, noteDocumentSeq };
