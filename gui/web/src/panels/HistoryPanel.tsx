import {
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { loadHistoryDiff } from "../api";
import { historyAvailability } from "../commands/historyAvailability";
import {
  openHistoryPreview,
  removeSnapshot,
  renameSnapshotNamed,
  returnToNow,
  saveSnapshotNamed,
  saveSnapshotRefusal,
} from "../commands/historyRestore";
import { executePointerCommand } from "../commands/pointer";
import { useIntervalTick } from "../hooks/useIntervalTick";
import { useLatestRequest } from "../hooks/useLatestRequest";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { useVirtualRows } from "../hooks/useVirtualRows";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { HISTORY_PREVIEW_REASON } from "../state/historyPreviewSlice";
import { useDaw } from "../state/useDaw";
import {
  HISTORY_ROOT_ID,
  type HistoryDiff,
  type HistoryEntryId,
  type HistoryGroup,
  type SavedSnapshotView,
} from "../types/project";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { errorMessage } from "../utils/apiError";
import { plural } from "../utils/format";
import { historyGroupKey } from "../utils/historyGroupKey";
import {
  historyHereIndex,
  historyStep,
  historyStepContext,
  historyStepPlace,
  isRootStep,
  ROOT_LABEL,
} from "../utils/historyStepLabel";
import { editOffReason } from "../utils/pausedShares";
import { toastCopy } from "../utils/toastCatalog";
import { CorrectionReport } from "./CorrectionReport";
import { HistoryRow, type HistoryRowModel } from "./history/HistoryRow";
import { SaveSnapshotForm } from "./history/SaveSnapshotForm";
import { SnapshotList } from "./history/SnapshotList";
import { defaultSnapshotName } from "./history/snapshotNames";

const TIME_REFRESH_MS = 60_000;

const START_ROW: HistoryRowModel = {
  group: { kind: "snapshot", label: "initial" },
  index: -1,
  key: "s-start",
  label: ROOT_LABEL,
  root: true,
  undone: false,
};

/** Initial history row height (rem) before measurement. */
export const HISTORY_ROW_ESTIMATE_REM = 2.25;
const EMPTY_GROUPS: HistoryGroup[] = [];
const EMPTY_SNAPSHOTS: SavedSnapshotView[] = [];

const HISTORY_ENTRY_LIMIT = 400;

function rowEntryId(
  row: HistoryRowModel,
  groups: readonly HistoryGroup[],
): HistoryEntryId | null {
  const first = groups[0];
  const id =
    row.index < 0
      ? first?.kind === "mutation"
        ? first.before_id
        : first?.id
      : row.group.kind === "mutation"
        ? row.group.after_id
        : row.group.id;
  return typeof id === "string" && id !== "" ? (id as HistoryEntryId) : null;
}

type DiffView = {
  selected: { key: string; request: number } | null;
  diff: HistoryDiff | null;
  showRaw: boolean;
  loading: boolean;
};

const NEEDS_EDITOR_REASON = "Undo and redo need Editor access.";

export function HistoryPanel() {
  const {
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    preview,
    snapshotFormRequest,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
    preview: s.historyPreview,
    snapshotFormRequest: s.snapshotFormRequest,
  }));
  const canEdit = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const guest = guestMode != null;
  const available = historyAvailability({
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    historyPreview: preview,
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

  const listRef = useRef<HTMLOListElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const [formOpen, setFormOpen] = useState(false);
  const formRequestSeen = useRef(snapshotFormRequest);
  useEffect(() => {
    if (formRequestSeen.current === snapshotFormRequest) return;
    formRequestSeen.current = snapshotFormRequest;
    setFormOpen(true);
  }, [snapshotFormRequest]);
  const saveButton = useRef<HTMLDivElement>(null);
  const closeForm = () => {
    setFormOpen(false);
    requestAnimationFrame(() =>
      saveButton.current
        ?.querySelector<HTMLButtonElement>("[data-snapshot-save]")
        ?.focus(),
    );
  };
  const lastPreview = useRef(preview);
  const headAtPreview = useRef<string | null>(null);
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const history = project?.history;
  const groups = history?.groups ?? EMPTY_GROUPS;
  const snapshots = history?.snapshots ?? EMPTY_SNAPSHOTS;
  const headId = history?.head_id ?? null;
  useLayoutEffect(() => {
    const before = lastPreview.current;
    lastPreview.current = preview;
    if (preview !== null) {
      headAtPreview.current = headId;
      return;
    }
    if (before === null) return;
    const panel = panelRef.current;
    if (!panel) return;
    const moved = headAtPreview.current !== headId;
    const target = moved
      ? panel.querySelector<HTMLElement>('[aria-current="step"]')
      : panel.querySelector<HTMLElement>(
          before.target.snapshotId !== undefined
            ? `[data-snapshot-id="${CSS.escape(before.target.snapshotId)}"]`
            : `[data-history-key="${CSS.escape(before.rowKey)}"]`,
        );
    target?.focus();
  }, [preview, headId]);
  const tracks = project?.tracks;
  const stepCtx = useMemo(
    () => historyStepContext(tracks ? { tracks } : null),
    [tracks],
  );
  const rows = useMemo<HistoryRowModel[]>(() => {
    const listed = groups.flatMap((group, index) => {
      const step = historyStep(group, stepCtx);
      if (step.hidden) return [];
      return [
        {
          group,
          index,
          key: historyGroupKey(group, index),
          label: step.label,
          root: isRootStep(group),
          undone:
            !isRootStep(group) &&
            history != null &&
            historyStepPlace(history, group) === "undone",
        },
      ];
    });
    if (listed.length === 0 || listed.some((row) => row.root)) {
      return listed;
    }
    const pruned = (history?.entries?.length ?? 0) >= HISTORY_ENTRY_LIMIT;
    return [
      pruned && listed[0]
        ? { ...START_ROW, label: `Before ${listed[0].label}` }
        : START_ROW,
      ...listed,
    ];
  }, [groups, history, stepCtx]);
  const hereKey = useMemo(() => {
    if (!history) return null;
    const here = historyHereIndex(history, stepCtx);
    if (here !== null) {
      return rows.find((row) => row.index === here)?.key ?? null;
    }
    return rows.find((row) => row.root)?.key ?? null;
  }, [history, stepCtx, rows]);
  const stepCount = rows.filter((row) => !row.root).length;
  const keys = useMemo(() => rows.map((row) => row.key), [rows]);
  const selectedIndex = selectedKey === null ? -1 : keys.indexOf(selectedKey);
  const selectedGroup = rows[selectedIndex]?.group;
  useIntervalTick(TIME_REFRESH_MS, true);
  const correctionId =
    !guest &&
    selectedGroup?.operation === "precorrect_transcript" &&
    typeof selectedGroup.params?.command_id === "string"
      ? selectedGroup.params.command_id
      : null;
  const focusedIndex = focusedKey === null ? -1 : keys.indexOf(focusedKey);
  const previewLeft =
    preview !== null &&
    preview.target.snapshotId === undefined &&
    !keys.includes(preview.rowKey);
  useLayoutEffect(() => {
    if (!previewLeft) return;
    const daw = useDawStore.getState();
    daw.setHistoryPreview(null);
    daw.announceStatus(toastCopy("history.previewLeft"), { toast: false });
  }, [previewLeft]);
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
    count: rows.length,
    getItemKey,
    estimateRem: HISTORY_ROW_ESTIMATE_REM,
    pinned,
  });

  if (!project) {
    return null;
  }

  const historyHydrated = project.meta.hydration?.history_groups !== false;

  const moveReason = (action: "undo" | "redo"): string | undefined =>
    preview !== null
      ? HISTORY_PREVIEW_REASON
      : !canEdit
        ? editOffReason(projectPath, NEEDS_EDITOR_REASON)
        : busy
          ? BUSY_REASON
          : !available[action].ok
            ? available[action].reason
            : undefined;
  const saveReason = busy
    ? BUSY_REASON
    : !available.saveSnapshot.ok
      ? available.saveSnapshot.reason
      : (saveSnapshotRefusal() ?? undefined);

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

  const markedEntries = new Set(snapshots.map((saved) => saved.entry_id));
  const pressRow = (row: HistoryRowModel) => {
    const g = row.group;
    if (
      g.kind === "mutation" &&
      g.before_index != null &&
      g.after_index != null
    ) {
      void openDiff(row.key, g.before_index, g.after_index);
    }
    if (guest) return;
    if (hereKey === row.key) {
      if (preview !== null) returnToNow();
      return;
    }
    const entryId = rowEntryId(row, groups);
    if (entryId === null) return;
    void openHistoryPreview(projectPath, {
      target: { entryId },
      rowKey: row.key,
      label: row.label,
      at: g.created_at ?? null,
    });
  };

  const renderRow = (row: HistoryRowModel): ReactNode => {
    const entryId = rowEntryId(row, groups);
    return (
      <HistoryRow
        row={row}
        selected={
          preview !== null
            ? preview.rowKey === row.key
            : selectedKey === row.key
        }
        here={hereKey === row.key}
        marked={
          (entryId !== null && markedEntries.has(entryId)) ||
          (row.root && markedEntries.has(HISTORY_ROOT_ID))
        }
        onFocus={() => setFocusedKey(row.key)}
        onBlur={() => setFocusedKey(null)}
        onPress={() => pressRow(row)}
      />
    );
  };

  const snapshotNames = snapshots.map((saved) => saved.name);
  const previewSnapshot = (saved: SavedSnapshotView) =>
    openHistoryPreview(projectPath, {
      target: { snapshotId: saved.id },
      rowKey: `snapshot:${saved.id}`,
      label: saved.name,
      at: saved.created_at,
    });
  const snapshotActions = {
    onPreview: (saved: SavedSnapshotView) => void previewSnapshot(saved),
    onGoBack: (saved: SavedSnapshotView) => void previewSnapshot(saved),
    onRename: async (saved: SavedSnapshotView, name: string) => {
      let renamed = false;
      await run(async () => {
        renamed =
          (await renameSnapshotNamed(projectPath, saved.id, name)).status ===
          "ok";
      });
      return renamed;
    },
    onDelete: (saved: SavedSnapshotView) =>
      void run(() => removeSnapshot(projectPath, saved.id, saved.name)),
  };

  return (
    <div className="history-panel" ref={panelRef} id={panelId} data-hosts-toast>
      <div className="history-toolbar">
        <div className="history-toolbar-actions" ref={saveButton}>
          <Button
            disabledReason={moveReason("undo")}
            onClick={() => void runHistoryAction("undo")}
          >
            Undo
          </Button>
          <Button
            disabledReason={moveReason("redo")}
            onClick={() => void runHistoryAction("redo")}
          >
            Redo
          </Button>
          {!guest ? (
            <Button
              data-snapshot-save=""
              disabledReason={saveReason}
              aria-expanded={formOpen}
              onClick={() => setFormOpen(true)}
            >
              {preview !== null
                ? "Save this point as a snapshot"
                : "Save a snapshot…"}
            </Button>
          ) : null}
          {historyHydrated ? (
            <span className="transcript-meta">
              {stepCount === 0
                ? "No edits yet"
                : `${stepCount} ${plural(stepCount, "step")}`}
            </span>
          ) : null}
        </div>
        <InlineError message={error} />
        {formOpen && !guest ? (
          <SaveSnapshotForm
            initialName={defaultSnapshotName(snapshotNames)}
            taken={snapshotNames}
            label="Snapshot name"
            submitLabel="Save"
            onSubmit={(name) =>
              run(async () => {
                const saved = await saveSnapshotNamed(projectPath, name);
                if (saved.status === "ok") closeForm();
              })
            }
            onCancel={closeForm}
          />
        ) : null}
      </div>
      {!guest ? (
        <SnapshotList
          snapshots={snapshots}
          selectedId={preview?.target.snapshotId ?? null}
          actions={snapshotActions}
        />
      ) : null}
      {!historyHydrated ? (
        <p className="transcript-meta">Loading history…</p>
      ) : null}
      <ol
        ref={listRef}
        className={`history-list${virtualized ? " is-virtualized" : ""}`}
        aria-busy={!historyHydrated || undefined}
        role="list"
        aria-label={`History, ${rows.length} ${plural(rows.length, "item")}`}
      >
        {virtualized ? (
          <>
            <li
              className="history-virtual-spacer"
              aria-hidden="true"
              style={{ height: totalSize }}
            />
            {virtualItems.map((item) => (
              <li
                key={item.key}
                className="history-row-slot"
                {...slotProps(item)}
              >
                {renderRow(rows[item.index]!)}
              </li>
            ))}
          </>
        ) : (
          rows.map((row) => <li key={row.key}>{renderRow(row)}</li>)
        )}
      </ol>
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
                {showRaw ? "Summary" : "Details"}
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
