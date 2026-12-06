import {
  Fragment,
  type ReactNode,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { loadHistoryDiff } from "../api";
import { historyAvailability } from "../commands/historyAvailability";
import { executePointerCommand } from "../commands/pointer";
import { useLatestRequest } from "../hooks/useLatestRequest";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { useVirtualRows } from "../hooks/useVirtualRows";
import { canApplyPass12 } from "../shareMode";
import { useDaw } from "../state/useDaw";
import type { HistoryDiff, HistoryGroup } from "../types/project";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { errorMessage } from "../utils/apiError";
import { plural } from "../utils/format";
import { historyGroupKey } from "../utils/historyGroupKey";
import { CorrectionReport } from "./CorrectionReport";

function groupTitle(g: HistoryGroup): string {
  return g.title ?? g.label ?? g.operation ?? "snapshot";
}

/** Initial history row height (rem) before measurement. */
export const HISTORY_ROW_ESTIMATE_REM = 2.25;
const EMPTY_GROUPS: HistoryGroup[] = [];

type DiffView = {
  selected: { key: string; request: number } | null;
  diff: HistoryDiff | null;
  showRaw: boolean;
  loading: boolean;
};

const NEEDS_EDITOR_REASON = "Undo and redo need Editor access.";

export function HistoryPanel() {
  const { project, projectPath, guestMode, shareCapabilities } = useDaw(
    (s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
    }),
  );
  const canEdit = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const guest = guestMode != null;
  const available = historyAvailability({
    project,
    projectPath,
    guestMode,
    shareCapabilities,
  });
  const [view, setView] = useState<DiffView>({
    selected: null,
    diff: null,
    showRaw: false,
    loading: false,
  });
  const { diff, showRaw, loading } = view;
  const selectedKey = view.selected?.key ?? null;
  /** Only the latest diff request may apply its result. */
  const diffRequest = useLatestRequest();
  const committedDiffOwner = useRef<number | null>(null);
  useLayoutEffect(() => {
    const previous = committedDiffOwner.current;
    const current = view.selected?.request ?? null;
    committedDiffOwner.current = current;
    if (
      previous !== null &&
      previous !== current &&
      diffRequest.isCurrent(previous)
    ) {
      diffRequest.invalidate();
    }
  }, [view.selected, diffRequest]);

  const listRef = useRef<HTMLDivElement>(null);
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const groups = project?.history.groups ?? EMPTY_GROUPS;
  const keys = useMemo(() => groups.map(historyGroupKey), [groups]);
  const selectedIndex = selectedKey === null ? -1 : keys.indexOf(selectedKey);
  const selectedGroup = groups[selectedIndex];
  const correctionId =
    !guest &&
    selectedGroup?.operation === "precorrect_transcript" &&
    typeof selectedGroup.params?.command_id === "string"
      ? selectedGroup.params.command_id
      : null;
  const focusedIndex = focusedKey === null ? -1 : keys.indexOf(focusedKey);
  /** The selected step left `groups` (redo tail dropped, history reloaded). */
  const selectionStale = selectedKey !== null && selectedIndex === -1;
  const shownDiff = selectionStale ? null : diff;
  const diffLoading = loading && !selectionStale;
  const activeDiffRequest = selectionStale ? undefined : view.selected?.request;
  const { busy, error, run, setError } = useProjectMutation(
    undefined,
    activeDiffRequest,
  );
  // A step that left the list takes its selection, diff and pending load with
  // it, so a reload that brings the same key back starts unselected.
  if (selectionStale) {
    setView({ ...view, selected: null, diff: null, loading: false });
  }
  // Pinned rows: the selected and the focused step.
  const pinned = useMemo(
    () => [selectedIndex, focusedIndex].filter((index) => index >= 0),
    [selectedIndex, focusedIndex],
  );
  const getItemKey = useCallback((i: number) => keys[i] ?? i, [keys]);
  const {
    virtualized,
    items: virtualItems,
    totalSize,
    slotProps,
  } = useVirtualRows(listRef, {
    count: groups.length,
    getItemKey,
    estimateRem: HISTORY_ROW_ESTIMATE_REM,
    pinned,
  });

  if (!project) {
    return null;
  }

  const historyHydrated = project.meta.hydration?.history_groups !== false;

  const runHistoryAction = async (action: "undo" | "redo") => {
    await run(async () => {
      await executePointerCommand(
        action === "undo" ? "history.undo" : "history.redo",
      );
      diffRequest.invalidate();
      setView((current) => ({
        ...current,
        selected: null,
        diff: null,
        loading: false,
      }));
    });
  };

  const openDiff = async (
    key: string,
    beforeIndex: number,
    afterIndex: number,
  ) => {
    const request = diffRequest.begin();
    setView((current) => ({
      ...current,
      selected: { key, request },
      loading: true,
    }));
    setError(null);
    try {
      const d = await loadHistoryDiff(projectPath, beforeIndex, afterIndex);
      if (!diffRequest.isCurrent(request)) return;
      setView((current) =>
        current.selected?.request === request
          ? { ...current, diff: d, showRaw: false, loading: false }
          : current,
      );
    } catch (e) {
      if (!diffRequest.isCurrent(request)) return;
      setView((current) =>
        current.selected?.request === request
          ? { ...current, diff: null, loading: false }
          : current,
      );
      setError(errorMessage(e, "Could not load the history diff"), request);
    }
  };

  const renderRow = (g: HistoryGroup, i: number): ReactNode => {
    const key = keys[i]!;
    const clickable =
      g.kind === "mutation" && g.before_index != null && g.after_index != null;
    const selected = selectedKey === key;
    const rowClass = `history-row${clickable ? " clickable" : ""}${selected ? " selected" : ""}`;
    const rowBody = (
      <>
        <span className="history-kind">
          {g.kind === "mutation" ? "⟳" : "•"}
        </span>
        <span className="history-title">{groupTitle(g)}</span>
        {g.created_at && (
          <span className="history-when">
            {g.created_at.replace("T", " ").slice(0, 19)}
          </span>
        )}
      </>
    );
    if (clickable) {
      return (
        <button
          data-history-index={i}
          onFocus={() => setFocusedKey(key)}
          onBlur={() => setFocusedKey(null)}
          type="button"
          className={rowClass}
          onClick={() => void openDiff(key, g.before_index!, g.after_index!)}
        >
          {rowBody}
        </button>
      );
    }
    return (
      <div className={rowClass} data-history-index={i}>
        {rowBody}
      </div>
    );
  };

  return (
    <div className="history-panel">
      <div className="history-toolbar">
        <div className="history-toolbar-actions">
          <Button
            disabledReason={
              !canEdit
                ? NEEDS_EDITOR_REASON
                : busy
                  ? BUSY_REASON
                  : !available.undo.ok
                    ? guest
                      ? available.undo.reason
                      : "Make an edit to undo it."
                    : undefined
            }
            onClick={() => void runHistoryAction("undo")}
          >
            Undo
          </Button>
          <Button
            disabledReason={
              !canEdit
                ? NEEDS_EDITOR_REASON
                : busy
                  ? BUSY_REASON
                  : !available.redo.ok
                    ? guest
                      ? available.redo.reason
                      : "Undo an edit first to redo it."
                    : undefined
            }
            onClick={() => void runHistoryAction("redo")}
          >
            Redo
          </Button>
          {historyHydrated ? (
            <span className="transcript-meta">
              {groups.length === 0
                ? "No edits yet"
                : `${groups.length} ${plural(groups.length, "step")}`}
            </span>
          ) : null}
        </div>
        <InlineError message={error} />
      </div>
      {!historyHydrated ? (
        <p className="transcript-meta">Loading history…</p>
      ) : null}
      <div
        ref={listRef}
        className={`history-list${virtualized ? " is-virtualized" : ""}`}
        aria-busy={!historyHydrated || undefined}
        {...(virtualized
          ? { role: "list", "aria-label": `History, ${groups.length} steps` }
          : {})}
      >
        {virtualized ? (
          <>
            <div
              className="history-virtual-spacer"
              aria-hidden="true"
              style={{ height: totalSize }}
            />
            {virtualItems.map((item) => (
              <div
                key={item.key}
                className="history-row-slot"
                {...slotProps(item)}
              >
                {renderRow(groups[item.index]!, item.index)}
              </div>
            ))}
          </>
        ) : (
          groups.map((g, i) => (
            <Fragment key={keys[i]}>{renderRow(g, i)}</Fragment>
          ))
        )}
      </div>
      {(shownDiff || diffLoading) && (
        <div className="history-diff">
          <div className="history-diff-header">
            <strong>
              {diffLoading
                ? "Loading…"
                : (shownDiff?.to_label?.replace(/^after\s+/, "") ?? "Diff")}
            </strong>
            {shownDiff && (
              <Button
                className="transcript-follow-btn"
                onClick={() =>
                  setView((current) => ({
                    ...current,
                    showRaw: !current.showRaw,
                  }))
                }
              >
                {showRaw ? "Summary" : "Raw JSON"}
              </Button>
            )}
          </div>
          {shownDiff && !showRaw && (
            <ul className="history-summary">
              {(shownDiff.summary?.length
                ? shownDiff.summary
                : ["No summary available"]
              ).map((line, i) => (
                <li key={`${line}-${i}`}>{line}</li>
              ))}
            </ul>
          )}
          {shownDiff && correctionId && (
            <CorrectionReport
              key={`${projectPath}:${correctionId}`}
              projectPath={projectPath}
              commandId={correctionId}
            />
          )}
          {shownDiff && showRaw && (
            <pre className="history-raw">
              {JSON.stringify(shownDiff.diff, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
