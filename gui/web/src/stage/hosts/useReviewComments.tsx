import { useEffect, useMemo, useRef, useState } from "react";
import { commentTimeLabel } from "../../comments/commentTimeLabel";
import { playComment, playCommentAt } from "../../comments/playComment";
import {
  setCommentResolved,
  useCommentActions,
} from "../../comments/useCommentActions";
import { useOutbox } from "../../comments/useOutbox";
import { withWaitingPosts } from "../../comments/waitingPosts";
import { useShortLayoutViewport } from "../../hooks/useShortLayoutViewport";
import { useCommentPicture } from "../../panels/useCommentPicture";
import { stepUndecided } from "../../review/advance";
import {
  commentEntriesOf,
  commentIdOf,
  commentItemId,
} from "../../review/reviewItems";
import type {
  ReviewFilter,
  ReviewItem,
  ReviewSort,
} from "../../review/reviewQueueModel";
import {
  canComment,
  canReply,
  canSetAction,
  commentRole,
  shareTokenFromKey,
} from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import {
  cancelOutbox,
  type OutboxRow,
  restoreOutbox,
  waitingSlot,
} from "../../state/outboxStore";
import { usesListenLayout } from "../../state/stageRoutes";
import { useItemDrafts } from "../../state/unsentText";
import { useDaw } from "../../state/useDaw";
import { CommentCard } from "../../system/CommentCard";
import { InlineError } from "../../ui";
import { errorMessage } from "../../utils/apiError";
import { commitCommentActor } from "../../utils/commentAuthor";
import { plural } from "../../utils/format";
import { toastCopy } from "../../utils/toastCatalog";
import { useStableCallback } from "../../utils/useStableCallback";
import { commentCardOf } from "./commentCardData";
import { useCommentComposer } from "./useCommentComposer";

export type CommentNav = {
  items: readonly ReviewItem[];
  filter: ReviewFilter;
  speaker?: string | null;
  sort?: ReviewSort;
  /** The selection now, not when the key was pressed. */
  selected: () => string | null;
  onSelect: (id: string | null) => void;
  /** Where focus goes when the toast closes. */
  root?: () => HTMLElement | null;
};

/**
 * The comments in the Review queue: one item per comment, the thread on its
 * card, and the field that posts a new one. A host opens the field with C; a
 * guest who may comment always has it, and only a host resolves. Resolving is
 * server state, not a Review decision, so it keeps its own optimistic state
 * and Undo.
 */
export function useReviewComments(guest: boolean) {
  const pictureAt = useCommentPicture();
  const { project, projectPath, guestMode, capabilities, shell, handheld } =
    useDaw((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      capabilities: s.shareCapabilities,
      shell: s.shellBreakpoint,
      handheld: s.handheldLandscape,
    }));
  const role = commentRole(projectPath, guestMode, guest);
  const mayComment = canComment(projectPath, guestMode, capabilities);
  const mayReply = canReply(projectPath, guestMode, capabilities);
  const mayAction = canSetAction(projectPath, capabilities);
  // The phone Viewer and Commenter page opens the field from the dock, closes
  // it without losing the text, and plays on again if the dock paused it.
  const listen = usesListenLayout(shell, guestMode, handheld);
  const short = useShortLayoutViewport();
  const docked = shell === "phone" && guest && !listen && !short;
  const { composer, posted, open, attachPictureFrame } = useCommentComposer({
    guest,
    listen,
    docked,
    alwaysOpen: guest && !listen,
    returnFocus: (field) => field?.closest<HTMLElement>(".rv-stage") ?? null,
  });
  const duration = project?.timeline_duration_sec ?? Number.NaN;
  const token = guest ? shareTokenFromKey(projectPath) : null;
  const outbox = useOutbox(token);
  const projectComments = project?.comments;
  const merged = useMemo(
    () =>
      token && projectComments
        ? withWaitingPosts(projectComments, outbox)
        : null,
    [token, projectComments, outbox],
  );
  const comments = merged ? merged.comments : projectComments;
  const [flipped, setFlipped] = useState<ReadonlyMap<string, boolean>>(
    new Map(),
  );
  const drafts = useItemDrafts("Your reply");
  const actions = useCommentActions({ role });
  const replyRef = useRef<HTMLTextAreaElement>(null);
  const inFlight = useRef(
    new Map<string, { to: boolean; done: Promise<boolean> }>(),
  );
  const posting = useRef(new Set<string>());
  const [postingIds, setPostingIds] = useState<ReadonlySet<string>>(new Set());
  const sent = useRef(new Set<string>());
  const [replyErrors, setReplyErrors] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [asked, setAsked] = useState<string | null>(null);
  const commentsById = useMemo(() => {
    const byId = new Map<string, NonNullable<typeof comments>[number]>();
    for (const c of comments ?? []) byId.set(c.id, c);
    return byId;
  }, [comments]);
  useEffect(() => {
    const landed = new Set(sent.current);
    sent.current.clear();
    setFlipped((prev) => {
      const kept = [...prev].filter(([id, to]) => {
        const now = commentsById.get(id)?.resolved;
        return now !== undefined && now !== to && !landed.has(id);
      });
      return kept.length === prev.size ? prev : new Map(kept);
    });
  }, [commentsById]);

  const entries = useMemo(
    () =>
      commentEntriesOf(
        comments ?? [],
        flipped,
        new Map(
          [...(merged?.waiting ?? [])].map(([slot, { state }]) => [
            slot,
            state,
          ]),
        ),
      ),
    [comments, flipped, merged],
  );

  const flip = (id: string, to: boolean | null) =>
    setFlipped((prev) => {
      const next = new Map(prev);
      if (to === null) next.delete(id);
      else next.set(id, to);
      return next;
    });
  // The optimistic value a failed send goes back to, not just "none": the
  // earlier Resolve's snapshot may not have landed yet.
  const readFlipped = useStableCallback(() => flipped);

  const resolve = async (
    commentId: string,
    resolved: boolean,
    nav?: CommentNav,
  ) => {
    const c = commentsById.get(commentId);
    const { announceStatus: say } = useDawStore.getState();
    if (!c) return;
    // Same target in flight: a duplicate. The opposite target waits its turn.
    const flight = inFlight.current.get(c.id);
    if (flight) {
      if (flight.to === resolved || !(await flight.done)) return;
      // Another waiter may have sent its own by now.
      if (inFlight.current.has(c.id)) return;
    } else if ((flipped.get(c.id) ?? c.resolved) === resolved) return;
    const itemId = commentItemId(c.id);
    sent.current.delete(c.id);
    const before = readFlipped().get(c.id) ?? null;
    flip(c.id, resolved);
    const next =
      nav && resolved
        ? stepUndecided(
            nav.items.map((i) =>
              i.id === itemId ? { ...i, result: "applied" as const } : i,
            ),
            itemId,
            "forward",
            nav.filter,
            nav.speaker ?? null,
            nav.sort ?? "kind",
          )
        : null;
    if (nav && resolved) nav.onSelect(next);
    const by = commitCommentActor(null, role);
    let settle: (ok: boolean) => void = () => {};
    const mine = {
      to: resolved,
      done: new Promise<boolean>((r) => {
        settle = r;
      }),
    };
    inFlight.current.set(c.id, mine);
    try {
      await setCommentResolved(c.id, resolved, by);
    } catch (error) {
      flip(c.id, before);
      if (nav?.selected() === next) nav.onSelect(itemId);
      say(errorMessage(error), { tone: "error" });
      settle(false);
      return;
    } finally {
      if (inFlight.current.get(c.id) === mine) inFlight.current.delete(c.id);
    }
    sent.current.add(c.id);
    settle(true);
    say(
      resolved
        ? `Resolved comment at ${commentTimeLabel(c)}`
        : "Comment reopened",
      resolved
        ? {
            reverse: {
              run: async () => {
                if (useDawStore.getState().projectPath !== projectPath)
                  return false;
                sent.current.delete(c.id);
                const back = readFlipped().get(c.id) ?? null;
                flip(c.id, false);
                try {
                  await setCommentResolved(c.id, false, by);
                  sent.current.add(c.id);
                } catch (error) {
                  flip(c.id, back);
                  throw error;
                }
                nav?.onSelect(itemId);
                return true;
              },
              done: "Comment reopened",
            },
            returnFocus: nav?.root,
          }
        : undefined,
    );
  };

  const dontSend = async (row: OutboxRow) => {
    if (!token || outbox.sending.has(row.id)) return;
    // The button that was pressed goes with the card: keep the keyboard on the stage.
    const active = document.activeElement;
    const stage =
      active instanceof HTMLElement
        ? active.closest<HTMLElement>(".rv-stage")
        : null;
    const removed = await cancelOutbox(token, row.id);
    if (removed === null) {
      useDawStore
        .getState()
        .announceStatus(toastCopy("review.sendingInProgress"));
      return;
    }
    if (removed.length === 0) return;
    if (
      stage &&
      (document.activeElement === active ||
        document.activeElement === document.body)
    ) {
      stage.focus({ preventScroll: true });
    }
    const noun = row.kind === "reply" ? "Reply" : "Comment";
    const replies = removed.length - 1;
    const what =
      replies > 0
        ? `${noun} and ${replies} ${plural(replies, "reply", "replies")}`
        : noun;
    const message = removed.some((item) => item.attempted)
      ? `Stopped retrying ${what.toLowerCase()}`
      : `${what} not sent`;
    useDawStore.getState().announceStatus(message, {
      reverse: {
        run: async () => {
          for (const item of removed) await restoreOutbox(token, item);
          return true;
        },
        done: `${what} put back`,
      },
      ...(stage ? { returnFocus: () => stage } : {}),
    });
  };

  const thread = (item: ReviewItem) => {
    const id = commentIdOf(item.id);
    const c = id !== null ? commentsById.get(id) : undefined;
    if (!c) return undefined;
    const resolved = item.result !== undefined;
    const draft = drafts.textOf(c.id);
    const mine = asked === c.id;
    const kept = merged?.waiting.get(c.id);
    const keptReplies = merged?.waitingReplies.get(c.id) ?? [];
    return (
      <>
        <CommentCard
          comment={commentCardOf(c, resolved, duration, keptReplies)}
          pictureUrl={pictureAt(c.timeline_start)}
          pending={
            kept
              ? {
                  state: "queued",
                  sending: kept.state === "sending",
                  onDontSend: () => void dontSend(kept.row),
                }
              : undefined
          }
          onDontSendReply={(replyId) => {
            const row = keptReplies.find(
              (r) => waitingSlot(r.row.id) === replyId,
            )?.row;
            if (row) void dontSend(row);
          }}
          onSelect={() => playComment(c)}
          onSelectTime={(sec) => playCommentAt(c, sec)}
          onResolve={
            !guest && resolved ? () => void resolve(c.id, false) : undefined
          }
          onToggleAction={
            mayAction
              ? (actionId, done) => {
                  setAsked(c.id);
                  void actions.toggleAction(
                    { ...c, id: merged?.serverId(c.id) ?? c.id },
                    actionId,
                    done,
                  );
                }
              : undefined
          }
          reply={
            mayReply
              ? {
                  body: draft,
                  onBodyChange: (next) => {
                    actions.typing(c, draft);
                    drafts.setText(c.id, next);
                  },
                  onSubmit: () => {
                    if (posting.current.has(c.id)) return;
                    posting.current.add(c.id);
                    setPostingIds(new Set(posting.current));
                    setAsked(c.id);
                    const fail = (msg: string) =>
                      setReplyErrors((prev) => ({ ...prev, [c.id]: msg }));
                    setReplyErrors((prev) => ({ ...prev, [c.id]: null }));
                    void actions.reply(c, draft, fail).then((ok) => {
                      posting.current.delete(c.id);
                      setPostingIds(new Set(posting.current));
                      if (ok) drafts.sent(c.id, draft);
                    });
                  },
                  state: postingIds.has(c.id) ? "posting" : "idle",
                  inputRef: replyRef,
                }
              : undefined
          }
        />
        <InlineError
          message={replyErrors[c.id] ?? (mine ? actions.error : null)}
        />
      </>
    );
  };

  return {
    entries,
    stageProps: {
      thread,
      composer,
      posted,
      onPlayComment: (id: string) => {
        const c = comments?.find((x) => x.id === commentIdOf(id));
        if (c) playComment(c);
      },
      onReply: () => replyRef.current?.focus(),
    },
    onComment: mayComment ? open : undefined,
    onAttachPictureFrame: mayComment ? attachPictureFrame : undefined,
    onResolve: (id: string, nav: CommentNav) => {
      const commentId = commentIdOf(id);
      if (commentId) void resolve(commentId, true, nav);
    },
  };
}
