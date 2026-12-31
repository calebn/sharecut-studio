import { useEffect, useId, useRef } from "react";
import { focusComposerFromKey } from "../commands/composerFocus";
import { useTriggerEffect } from "../hooks/useTriggerEffect";
import {
  DISMISS_FAILED_NOTE,
  dismissReason,
  NEEDS_ATTENTION,
  UNREADABLE_NOTE,
} from "../stage/frame/attentionLabel";
import { StatusRow } from "../system/StatusRow";
import { SystemIcon } from "../system/SystemIcon";
import { Button } from "../ui";
import type { ConflictSuggestion } from "./conflictRows";
import { RefineGateWaiver } from "./RefineGateWaiver";
import { focusFellBack } from "./reviewQueueHelpers";
import {
  type AttentionRow,
  attentionLabelOf,
  dismissHeld,
  pendingLabelOf,
  REVIEW_ATTENTION_ID,
  type ReviewAttention,
  waitingPostsLabelOf,
  waitingPostsOf,
} from "./reviewQueueModel";

/** A guest cut a newer host edit overlaps: Hear it, suggest it again, or drop it. */
function SuggestionRow({
  row,
  suggestion,
  actions,
}: {
  row: AttentionRow;
  suggestion: ConflictSuggestion;
  actions: NonNullable<ReviewAttention["suggestionActions"]>;
}) {
  return (
    <StatusRow
      state="needs-you"
      title={suggestion.title}
      secondaryAction={{
        label: "Hear",
        name: suggestion.names.hear,
        onAction: () => actions.onHear(row),
        disabledReason: actions.hearBlocked,
      }}
      action={{
        label: "Suggest again here",
        name: suggestion.names.suggestAgain,
        onAction: () => {
          void actions.onSuggestAgain(row);
        },
      }}
      tertiaryAction={{
        label: "Drop it",
        name: suggestion.names.drop,
        onAction: () => {
          void actions.onDrop(row);
        },
      }}
    />
  );
}

export function AttentionGroup({
  attention,
  waivedIds,
  onWaived,
  onFocusChange,
  onVanished,
}: {
  attention: ReviewAttention;
  waivedIds: ReadonlySet<string>;
  onWaived: (ids: readonly string[]) => void;
  onFocusChange: (inside: boolean) => void;
  onVanished: () => void;
}) {
  const { rows, pending, refineWaiverProject, posts } = attention;
  const reasonId = useId();
  const groupRef = useRef<HTMLDivElement>(null);
  const leaving = useRef<{
    id: string;
    index: number;
    toComposer?: boolean;
  } | null>(null);
  const focusOrder = [
    ...(posts?.returned.map((post) => post.id) ?? []),
    ...rows.map((row) => row.id),
  ];
  useEffect(() => {
    const group = groupRef.current;
    if (!group) return;
    const enter = () => {
      leaving.current = null;
      onFocusChange(true);
    };
    const leave = (event: FocusEvent) => {
      if (group.contains(event.relatedTarget as Node | null)) return;
      // Focus moved out while its element survives (a click-away or tab-out), not
      // because the element was removed (some engines fire focusout mid-removal, so
      // look once the removal has landed): the guest chose to go, so a later row
      // removal must not pull focus back.
      const target = event.target as Node | null;
      queueMicrotask(() => {
        if (target?.isConnected) leaving.current = null;
      });
      onFocusChange(false);
    };
    group.addEventListener("focusin", enter);
    group.addEventListener("focusout", leave);
    return () => {
      group.removeEventListener("focusin", enter);
      group.removeEventListener("focusout", leave);
    };
  }, [onFocusChange]);
  const vanished = useRef(onVanished);
  useEffect(() => {
    vanished.current = onVanished;
  });
  useEffect(
    () => () => {
      const mark = leaving.current;
      if (!mark) return;
      if (!mark.toComposer) {
        vanished.current();
        return;
      }
      // The field the words went back into may not have rendered yet.
      let frames = 0;
      const focusWhenReady = () => {
        if (focusComposerFromKey()) return;
        if (++frames > 10) vanished.current();
        else requestAnimationFrame(focusWhenReady);
      };
      focusWhenReady();
    },
    [],
  );
  const focusOrderKey = focusOrder.join("\n");
  useTriggerEffect(() => {
    const mark = leaving.current;
    if (!mark || focusOrder.includes(mark.id)) return;
    leaving.current = null;
    if (!focusFellBack(document.activeElement)) return;
    if (mark.toComposer && focusComposerFromKey()) return;
    const group = groupRef.current;
    if (!group) return;
    const nextId = focusOrder[Math.min(mark.index, focusOrder.length - 1)];
    const target =
      nextId === undefined
        ? null
        : group.querySelector<HTMLElement>(
            `[data-attention-row="${CSS.escape(nextId)}"] button`,
          );
    (target ?? group).focus();
  }, [focusOrderKey]);
  const leaveAfter =
    (act: (row: AttentionRow) => void | Promise<void>) =>
    (row: AttentionRow) => {
      leaving.current = {
        id: row.id,
        index: focusOrder.indexOf(row.id),
      };
      return act(row);
    };
  const leaveAfterPost =
    (act: (id: string) => void, toComposer = false) =>
    (id: string) => {
      leaving.current = { id, index: focusOrder.indexOf(id), toComposer };
      act(id);
    };
  const held = dismissHeld(attention);
  const failure = attention.unreadable
    ? UNREADABLE_NOTE
    : attention.dismissFailed
      ? DISMISS_FAILED_NOTE
      : null;
  return (
    <div
      ref={groupRef}
      id={REVIEW_ATTENTION_ID}
      role="group"
      className="rv-group"
      tabIndex={-1}
      aria-label={attentionLabelOf(attention)}
    >
      <div className="rv-group-head">
        <SystemIcon name="triangle-alert" size={16} />
        <span className="rv-group-name">{NEEDS_ATTENTION}</span>
        <span className="sys-mono rv-group-count">
          {pending +
            rows.length +
            waitingPostsOf(posts) +
            (posts?.returned.length ?? 0) || "!"}
        </span>
        {rows.length > 0 && attention.canDismiss ? (
          <Button
            className="rv-bulk-action"
            aria-disabled={held || undefined}
            aria-describedby={held ? reasonId : undefined}
            tip={held ? dismissReason(attention) : undefined}
            onClick={() => {
              if (!held) attention.onDismissAll();
            }}
          >
            Dismiss all
          </Button>
        ) : null}
      </div>
      {held && rows.length > 0 && attention.canDismiss ? (
        <p id={reasonId} className="ui-field-hint rv-group-reason">
          {dismissReason(attention)}
        </p>
      ) : null}
      {failure ? (
        <StatusRow
          state="failed"
          title={failure}
          action={{ label: "Retry", onAction: attention.onRetry }}
        />
      ) : null}
      {pending > 0 ? (
        <div className="rv-check">
          <StatusRow
            state="needs-you"
            title={pendingLabelOf(pending)}
            detail={attention.pendingNote}
            action={
              attention.onSendNow
                ? { label: "Send now", onAction: attention.onSendNow }
                : undefined
            }
          />
        </div>
      ) : null}
      {posts && waitingPostsOf(posts) > 0 ? (
        <div className="rv-check">
          <StatusRow
            state="needs-you"
            title={waitingPostsLabelOf(posts.waiting)}
          />
        </div>
      ) : null}
      {posts?.returned.map((post) => (
        <div key={post.id} className="rv-check" data-attention-row={post.id}>
          <StatusRow
            state="needs-you"
            title={`${post.what} was not posted`}
            detail={post.reason}
            action={{
              label: "Copy",
              name: `Copy ${post.what.toLowerCase()}`,
              onAction: () => posts.onCopy(post.id),
            }}
            secondaryAction={
              posts.onPutBack && post.canPutBack
                ? {
                    label: "Put it back",
                    name: `Put it back in the comment field: ${post.what.toLowerCase()}`,
                    onAction: () =>
                      posts.onPutBack &&
                      leaveAfterPost(posts.onPutBack, true)(post.id),
                  }
                : undefined
            }
            tertiaryAction={{
              label: "Dismiss",
              name: `Dismiss ${post.what.toLowerCase()}`,
              onAction: () => leaveAfterPost(posts.onDismiss)(post.id),
            }}
          />
          <p className="rv-returned-text">{post.text}</p>
        </div>
      ))}
      {rows.map((row) => (
        <div key={row.id} className="rv-check" data-attention-row={row.id}>
          {row.suggestion && attention.suggestionActions ? (
            <SuggestionRow
              row={row}
              suggestion={row.suggestion}
              actions={{
                ...attention.suggestionActions,
                onSuggestAgain: leaveAfter(
                  attention.suggestionActions.onSuggestAgain,
                ),
                onDrop: leaveAfter(attention.suggestionActions.onDrop),
              }}
            />
          ) : (
            <StatusRow
              state="needs-you"
              title={row.title}
              detail={row.detail || undefined}
              action={
                row.inspectHistory && attention.onInspectHistory
                  ? {
                      label: "Inspect History",
                      onAction: attention.onInspectHistory,
                    }
                  : row.typed !== undefined && attention.onCopyTyped
                    ? {
                        label: "Copy",
                        name: "Copy your text",
                        onAction: () =>
                          attention.onCopyTyped?.(row.typed ?? ""),
                      }
                    : undefined
              }
            />
          )}
          {row.typed === undefined ? null : (
            <p className="rv-returned-text">{row.typed}</p>
          )}
          {row.refineReason !== undefined &&
          refineWaiverProject !== undefined ? (
            <RefineGateWaiver
              projectPath={refineWaiverProject}
              reason={row.refineReason}
              waived={waivedIds.has(row.id)}
              onWaived={() =>
                onWaived(
                  rows
                    .filter((other) => other.refineReason !== undefined)
                    .map((other) => other.id),
                )
              }
            />
          ) : null}
        </div>
      ))}
    </div>
  );
}
