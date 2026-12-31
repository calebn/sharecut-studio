import {
  memo,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { ModelNeedRow } from "../models";
import type { DecisionKind } from "../system/decisionKinds";
import { QueueRow, type QueueRowProps } from "../system/QueueRow";
import { Skeleton } from "../system/Skeleton";
import { StatusRow } from "../system/StatusRow";
import { SystemIcon } from "../system/SystemIcon";
import { hasCutsSaved } from "../system/seconds";
import { hintOf, iconOf, verbOf } from "../system/verbDisplay";
import { Button, EmptyState } from "../ui";
import { isUnavailable, useDisabledReasonNote } from "../ui/disabledReason";
import { formatSpan } from "../utils/formatSpan";
import { useStableCallback } from "../utils/useStableCallback";
import { OpenRow } from "./OpenRow";
import { AttentionGroup } from "./ReviewAttentionGroup";
import { ReviewFilterBar } from "./ReviewFilterBar";
import { type BulkProgress, BulkRow, GroupHeader } from "./ReviewGroupHeader";
import { reviewCompletenessOf, reviewSubsetCount } from "./reviewCompleteness";
import { CHECK_ID } from "./reviewItems";
import {
  focusFellBack,
  quietNoun,
  visibleFilterIds,
} from "./reviewQueueHelpers";
import {
  attentionVisible,
  commentLine,
  decidedItems,
  filterItems,
  groupQueue,
  kindInFilter,
  lowRiskBulk,
  progressLine,
  type ReviewFilter,
  type ReviewItem,
  resultText,
  speakersOf,
  timeQueue,
} from "./reviewQueueModel";
import type {
  QueueJob,
  ReviewContent,
  ReviewQueueProps,
  UnsureContext,
} from "./reviewQueueTypes";

export type {
  BulkProgress,
  QueueJob,
  ReviewContent,
  ReviewQueueProps,
  UnsureContext,
};

const REVEAL_MARGIN = 4;

type DecidedRowProps = Omit<
  QueueRowProps,
  "decided" | "onSelect" | "onVerb" | "onKeep"
> & {
  id: string;
  result: "applied" | "kept";
  resultText: string;
  selectable: boolean;
  onPick: (id: string, kind: DecisionKind) => void;
};

const DecidedRow = memo(function DecidedRow({
  id,
  result,
  resultText: text,
  selectable,
  onPick,
  ...row
}: DecidedRowProps) {
  const decided = useMemo(() => ({ result, text }), [result, text]);
  return (
    <QueueRow
      {...row}
      decided={decided}
      onSelect={selectable ? () => onPick(id, row.kind) : undefined}
    />
  );
});

export function ReviewQueue({
  items,
  content,
  selectedId,
  filter,
  speaker = null,
  sort = "kind",
  job,
  bulkRunning,
  guest = false,
  canDecide = !guest,
  emptyInCard = true,
  assistantsWait,
  state = "ready",
  detailKind,
  attention,
  onFilter,
  onSpeaker,
  onSort,
  onSelect,
  onOpenCheck,
  onPlayComment,
  onVerb,
  onKeep,
  onBulk,
  onBulkIds,
  onFindMore,
  findMoreDisabled,
  onRetry,
}: ReviewQueueProps) {
  const [showDecided, setShowDecided] = useState(false);
  const [viewOpen, setViewOpen] = useState(false);
  const viewTriggerRef = useRef<HTMLButtonElement | null>(null);
  const [waived, setWaived] = useState<ReadonlySet<string>>(() => new Set());
  const completeness = reviewCompletenessOf(items, detailKind, speaker);
  const { counts } = completeness;
  const filterIds = visibleFilterIds(canDecide, guest, items);
  const effectiveFilter: ReviewFilter = filterIds.includes(filter)
    ? filter
    : "all";
  const shown = filterItems(items, effectiveFilter, speaker);
  const people = canDecide && onSpeaker ? speakersOf(items) : [];
  // With one kind of item the grouping has nothing to separate, so a
  // comments-only queue (no bulk verbs on the groups) lists by time.
  const oneKind = new Set(items.map((item) => item.kind)).size <= 1;
  const timeOnly = !canDecide && oneKind;
  const sortable = !!onSort && (canDecide || !oneKind);
  const byTime = sort === "time" || timeOnly;
  const groups = byTime ? [] : groupQueue(shown);
  const inTime = byTime ? timeQueue(shown) : [];
  const lowRisk = canDecide && !bulkRunning ? lowRiskBulk(shown) : null;
  const lowRiskLabel = lowRisk
    ? `${verbOf(lowRisk.verb).label} ${lowRisk.ids.length} clean ${lowRisk.ids.length === 1 ? "edit" : "edits"}`
    : "";
  const decided = decidedItems(shown);
  // The group has left the queue; the row follows the filter that showed it.
  const cuttingAlone =
    !!bulkRunning &&
    kindInFilter(bulkRunning.kind, effectiveFilter) &&
    !groups.some((g) => g.kind === bulkRunning.kind);
  const showAttention = attentionVisible(attention, effectiveFilter);
  const listed = new Set(attention?.rows.map((row) => row.id));
  if ([...waived].some((id) => !listed.has(id)))
    setWaived(new Set([...waived].filter((id) => listed.has(id))));
  const attentionFocused = useRef(false);
  const progressRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (showAttention || !attentionFocused.current) return;
    attentionFocused.current = false;
    if (!focusFellBack(document.activeElement)) return;
    progressRef.current?.focus();
  }, [showAttention]);
  const showFilter = canDecide || !oneKind || effectiveFilter !== "all";
  // Only a host resolves, so a guest's count of resolved comments shows once the
  // host has resolved one; until then the line is a screen-reader anchor.
  const resolvedSome = items.some((item) => item.result !== undefined);
  // A quiet one-kind guest queue keeps its count available to screen readers.
  const quietLine = !canDecide && oneKind && !resolvedSome;
  const statusLine = canDecide
    ? (completeness.unavailableMessage ?? progressLine(items))
    : resolvedSome || !oneKind
      ? commentLine(items)
      : `${items.length} ${quietNoun(items)}`;
  const reason = useDisabledReasonNote(guest ? undefined : findMoreDisabled);

  const pick = useStableCallback((id: string, kind: DecisionKind) => {
    onSelect(id);
    if (kind === "comment") onPlayComment?.(id);
  });
  const verb = useStableCallback((id: string) => onVerb?.(id));
  const keep = useStableCallback((id: string) => onKeep?.(id));

  const hasSelectedRow =
    selectedId !== null &&
    (shown.some(
      (item) => item.id === selectedId && item.result === undefined,
    ) ||
      (showDecided && decided.some((item) => item.id === selectedId)));
  const queueRef = useRef<HTMLElement>(null);
  const revealedFor = useRef<string | null>(null);
  const revealKey = `${selectedId}|${effectiveFilter}|${speaker}|${sort}`;
  useLayoutEffect(() => {
    if (state !== "ready") {
      revealedFor.current = null;
      return;
    }
    if (revealedFor.current === revealKey) return;
    const box = queueRef.current;
    const row = box?.querySelector<HTMLElement>(
      ".sys-queue-row[data-selected], .rv-check[data-selected]",
    );
    if (!box || !row) return;
    revealedFor.current = revealKey;
    const top = box.getBoundingClientRect().top + box.clientTop + REVEAL_MARGIN;
    const bottom = top + box.clientHeight - 2 * REVEAL_MARGIN;
    const rect = row.getBoundingClientRect();
    if (rect.top < top) box.scrollTop -= top - rect.top;
    else if (rect.bottom > bottom) box.scrollTop += rect.bottom - bottom;
  }, [state, revealKey, hasSelectedRow]);

  if (viewOpen && state !== "ready") setViewOpen(false);
  if (state !== "ready") {
    return (
      <section className="rv-queue" aria-label="Review queue">
        {state === "loading" ? (
          <Skeleton layout="list" rows={6} />
        ) : (
          <StatusRow
            state="failed"
            title="Could not load the queue"
            detail="Your decisions are saved."
            action={
              onRetry ? { label: "Try again", onAction: onRetry } : undefined
            }
          />
        )}
      </section>
    );
  }

  const progress = (
    <p
      ref={progressRef}
      tabIndex={-1}
      className={
        quietLine ? "rv-progress sys-mono sr-only" : "rv-progress sys-mono"
      }
      aria-live="polite"
    >
      {statusLine}
    </p>
  );
  const hasControls =
    showFilter || !guest || sortable || (people.length > 0 && !!onSpeaker);
  const speakerMenu = people.length > 0 && !!onSpeaker;
  const menuLabel =
    sortable && speakerMenu
      ? "Sort and speaker"
      : sortable
        ? "Sort"
        : speakerMenu
          ? "Speaker"
          : null;
  if (viewOpen && !menuLabel) setViewOpen(false);
  const narrowedLabel = speaker
    ? (items.find((item) => item.speaker?.id === speaker)?.speaker?.label ??
      "one speaker")
    : null;
  const narrowedText =
    narrowedLabel && onSpeaker ? `Showing ${narrowedLabel} only` : "";
  const findMore = guest ? null : (
    <Button
      className="rv-find-more"
      disabledReason={findMoreDisabled}
      onClick={onFindMore}
      tip={
        isUnavailable(findMoreDisabled)
          ? undefined
          : hintOf(verbOf("propose"))
            ? `Find more${hintOf(verbOf("propose"))}`
            : { text: "Find more", drawnOnly: true }
      }
      {...reason.describedBy}
    >
      <SystemIcon name={iconOf("propose")} size={14} />
      Find more
    </Button>
  );
  const filterRow = (
    <ReviewFilterBar
      showFilter={showFilter}
      filterIds={filterIds}
      effectiveFilter={effectiveFilter}
      counts={counts}
      onFilter={onFilter}
      menuLabel={menuLabel}
      viewOpen={viewOpen}
      onViewOpenChange={setViewOpen}
      viewTriggerRef={viewTriggerRef}
      sortable={sortable}
      byTime={byTime}
      onSort={onSort}
      speakerMenu={speakerMenu}
      speaker={speaker}
      people={people}
      wordsKnown={completeness.wordsKnown}
      onSpeaker={onSpeaker}
    />
  );
  const narrowed =
    narrowedLabel && onSpeaker ? (
      <p className="rv-narrowed">
        <span aria-hidden="true">{narrowedText}</span>
        <Button
          variant="link"
          onClick={() => {
            onSpeaker(null);
            viewTriggerRef.current?.focus();
          }}
        >
          Show everyone
        </Button>
      </p>
    ) : null;
  // With nothing to show above the rows, only the screen-reader line stays, and
  // outside the header so it takes no height.
  const header = hasControls ? (
    <header className="rv-head">
      <div className="rv-bar">
        {progress}
        {findMore}
      </div>
      {filterRow}
      {narrowed}
      <span aria-live="polite" className="sr-only">
        {narrowedText}
      </span>
    </header>
  ) : (
    progress
  );

  const renderItem = (item: ReviewItem, running?: BulkProgress) => {
    const { row, check, card } = content(item);
    const selected = item.id === selectedId;
    const unavailableWord =
      item.kind === "unsure-word" && isUnavailable(card.unsure?.disabledReason);
    if (check) {
      return (
        <div
          key={item.id}
          className="rv-check"
          data-selected={selected || undefined}
        >
          <StatusRow
            state="needs-you"
            title={check.title}
            detail={check.detail}
            action={{
              label: check.actionLabel,
              onAction: () => onSelect(item.id),
            }}
          />
        </div>
      );
    }
    const canKeep = !(
      !canDecide ||
      unavailableWord ||
      running ||
      item.running ||
      (guest && item.kind === "comment")
    );
    return (
      <OpenRow
        key={item.id}
        id={item.id}
        kind={item.kind}
        {...row}
        selected={selected}
        canVerb={canKeep && !item.blocked}
        canKeep={canKeep}
        onPick={pick}
        onVerb={verb}
        onKeep={keep}
      />
    );
  };

  return (
    <section className="rv-queue" aria-label="Review queue" ref={queueRef}>
      {header}
      {assistantsWait ? (
        <p className="rv-assistants">
          <span>Assistant edits wait for your review</span>
          <span aria-hidden="true">·</span>
          <Button variant="link" onClick={assistantsWait.onOpenSettings}>
            Settings
          </Button>
        </p>
      ) : null}
      {reason.note}
      {job?.needs ? (
        <ModelNeedRow model={job.needs} />
      ) : job?.error ? (
        <StatusRow
          state="failed"
          density="alert"
          title="Could not find more suggestions"
          details={job.error}
          action={
            job.gated &&
            !guest &&
            items.some((i) => i.id === CHECK_ID && i.result === undefined)
              ? {
                  label: "Check the transcript",
                  onAction: () =>
                    onOpenCheck ? onOpenCheck() : onSelect(CHECK_ID),
                }
              : onFindMore && !isUnavailable(findMoreDisabled)
                ? { label: "Try again", onAction: onFindMore }
                : undefined
          }
        />
      ) : job ? (
        <StatusRow
          state="running"
          density="alert"
          title={job.title}
          detail={
            job.progress === undefined
              ? undefined
              : `${Math.round(job.progress * 100)}%`
          }
          progress={job.progress}
        />
      ) : null}
      {showAttention ? (
        <AttentionGroup
          attention={attention}
          waivedIds={waived}
          onWaived={(ids) => setWaived(new Set(ids))}
          onFocusChange={(inside) => {
            attentionFocused.current = inside;
          }}
          onVanished={() => {
            if (focusFellBack(document.activeElement))
              progressRef.current?.focus();
          }}
        />
      ) : null}
      {lowRisk ? (
        <section className="rv-group" aria-label="Low-risk edits">
          <div className="rv-group-head">
            <SystemIcon name={iconOf("approve")} size={16} />
            <span className="rv-group-name">Low risk</span>
            <span className="sys-mono rv-group-count">
              {lowRisk.ids.length}
            </span>
            {hasCutsSaved(lowRisk.savedSeconds) ? (
              <span className="sys-mono">
                {formatSpan(lowRisk.savedSeconds)}
              </span>
            ) : null}
            <Button
              className="rv-bulk"
              onClick={() => onBulkIds?.(lowRisk.ids)}
            >
              <SystemIcon name={iconOf("approve")} size={14} />
              {lowRiskLabel}
            </Button>
          </div>
        </section>
      ) : null}
      {cuttingAlone ? (
        <section className="rv-group" aria-label="Cutting" aria-busy>
          <BulkRow running={bulkRunning} />
        </section>
      ) : null}
      {groups.length === 0 &&
      inTime.length === 0 &&
      !cuttingAlone &&
      !showAttention &&
      (counts[effectiveFilter] === null ||
        effectiveFilter !== "all" ||
        !canDecide ||
        !emptyInCard) ? (
        <EmptyState as="div" role="status">
          {counts[effectiveFilter] === null
            ? completeness.unavailableMessage
            : effectiveFilter !== "all"
              ? "Nothing here"
              : !canDecide
                ? "No comments yet"
                : "Nothing to decide"}
        </EmptyState>
      ) : null}
      {groups.map((group) => {
        const running =
          bulkRunning?.kind === group.kind ? bulkRunning : undefined;
        return (
          <section
            key={group.label}
            className="rv-group"
            aria-label={group.label}
            aria-busy={running ? true : undefined}
          >
            <GroupHeader
              group={group}
              running={running}
              canDecide={canDecide}
              onBulk={onBulk}
              onBulkIds={onBulkIds}
              count={reviewSubsetCount(
                group.items.length,
                detailKind,
                group.kind === "unsure-word",
              )}
            />
            {group.items.map((item) => renderItem(item, running))}
          </section>
        );
      })}
      {inTime.length > 0 ? (
        <section className="rv-group" aria-label="In time order">
          {timeOnly ? null : (
            <div className="rv-group-head">
              <SystemIcon name="clock" size={16} />
              <span className="rv-group-name">In time order</span>
              <span className="sys-mono rv-group-count">
                {counts[effectiveFilter] ?? "Count unavailable"}
              </span>
            </div>
          )}
          {inTime.map((item) => renderItem(item))}
        </section>
      ) : null}
      {decided.length > 0 ? (
        <section className="rv-group" aria-label="Decided">
          <button
            type="button"
            className="rv-decided-toggle"
            aria-expanded={showDecided}
            onClick={() => setShowDecided(!showDecided)}
          >
            <SystemIcon name="chevron-down" size={14} />
            Decided
            <span className="sys-mono">{decided.length}</span>
          </button>
          {showDecided
            ? decided.map((item) => (
                <DecidedRow
                  key={item.id}
                  id={item.id}
                  kind={item.kind}
                  {...content(item).row}
                  result={item.result ?? "kept"}
                  resultText={resultText(item)}
                  selected={item.id === selectedId}
                  selectable={item.kind === "comment"}
                  onPick={pick}
                />
              ))
            : null}
        </section>
      ) : null}
    </section>
  );
}
