import { useEffect, useState } from "react";
import {
  isDamagedSegment,
  loadSegmentDrift,
  loadSegments,
  type SegmentDriftRow,
  type SegmentListRow,
} from "../../api";
import { LIBRARY_CHANGED_EVENT } from "../../segments/libraryChanged";
import { selectedClipIdsOf } from "../../state/selection";
import { useDaw } from "../../state/useDaw";
import { formatTimeShort } from "../../utils/time";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";
import {
  type SelectedSegmentUpdate,
  useSelectedSegmentUpdate,
} from "./useSelectedSegmentUpdate";

type NewerSegment = {
  id: string;
  name: string;
  version: number;
  copies: { clipId: string; installedVersion: number }[];
};
type Dismissed = { scope: string; versions: ReadonlySet<string> };

const versionKey = ({ id, version }: NewerSegment) =>
  JSON.stringify([id, version]);

function newerSegments(
  report: readonly SegmentDriftRow[],
  rows: readonly SegmentListRow[],
): NewerSegment[] {
  const found = new Map<string, NewerSegment>();
  for (const drift of report) {
    if (drift.state !== "newer") continue;
    const row = rows.find(
      (candidate) =>
        candidate.id === drift.ref.segment_id &&
        !isDamagedSegment(candidate) &&
        candidate.version === drift.library_version,
    );
    if (!row || isDamagedSegment(row)) continue;
    const segment = found.get(row.id) ?? {
      id: row.id,
      name: row.name,
      version: row.version,
      copies: [],
    };
    segment.copies.push(
      ...drift.clips.map((clipId) => ({
        clipId,
        installedVersion: drift.ref.version,
      })),
    );
    found.set(row.id, segment);
  }
  return [...found.values()].sort((a, b) => a.id.localeCompare(b.id));
}

export function SegmentDriftNotice({ guestShare }: { guestShare: boolean }) {
  const selectedIds = useDaw((s) => selectedClipIdsOf(s.selection));
  const path = useDaw((s) => s.projectPath);
  const epoch = useDaw((s) => s.projectEpoch);
  const guestMode = useDaw((s) => s.guestMode);
  const libraryOpen = useDaw((s) => s.chrome.segmentLibraryOpen);
  const saveOpen = useDaw((s) => s.chrome.saveSegmentOpen);
  const hasClips = useDaw((s) => (s.project?.clips.clip_count ?? 0) > 0);
  const head = useDaw(
    (s) => s.project?.history.edit_head_id ?? s.project?.history.head_id,
  );
  const enabled = !guestShare && guestMode === null && !!path && hasClips;
  const [refresh, setRefresh] = useState(0);
  const [report, setReport] = useState<{
    key: string;
    segments: NewerSegment[];
  } | null>(null);
  const [dismissed, setDismissed] = useState<Dismissed | null>(null);
  const key = JSON.stringify([
    path,
    epoch,
    head,
    libraryOpen,
    saveOpen,
    refresh,
  ]);

  useEffect(() => {
    if (!enabled) return;
    const reload = () => setRefresh((value) => value + 1);
    window.addEventListener(LIBRARY_CHANGED_EVENT, reload);
    window.addEventListener("focus", reload);
    return () => {
      window.removeEventListener(LIBRARY_CHANGED_EVENT, reload);
      window.removeEventListener("focus", reload);
    };
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    void (async () => {
      try {
        const drift = await loadSegmentDrift(path, signal);
        if (signal.aborted) return;
        const rows = drift.some((row) => row.state === "newer")
          ? await loadSegments(signal)
          : [];
        if (!signal.aborted)
          setReport({ key, segments: newerSegments(drift, rows) });
      } catch {
        if (!signal.aborted) setReport(null);
      }
    })();
    return () => controller.abort();
  }, [enabled, key, path]);

  const scope = JSON.stringify([path, epoch]);
  const acknowledged = dismissed?.scope === scope ? dismissed.versions : null;
  const segments =
    enabled && report?.key === key
      ? report.segments.filter(
          (segment) => !acknowledged?.has(versionKey(segment)),
        )
      : [];
  const first = segments[0];
  const matches =
    selectedIds.length === 1
      ? segments.flatMap((segment) =>
          segment.copies
            .filter((copy) => copy.clipId === selectedIds[0])
            .map((copy) => ({ segment, copy })),
        )
      : [];
  const selected = matches.length === 1 ? matches[0] : undefined;
  const target: SelectedSegmentUpdate | null =
    selected && path
      ? {
          key: JSON.stringify([
            key,
            selected.copy.clipId,
            selected.copy.installedVersion,
            selected.segment.version,
          ]),
          projectPath: path,
          projectEpoch: epoch,
          head,
          clipId: selected.copy.clipId,
          segmentId: selected.segment.id,
          name: selected.segment.name,
          installedVersion: selected.copy.installedVersion,
          targetVersion: selected.segment.version,
        }
      : null;
  const flow = useSelectedSegmentUpdate(target);
  const { state } = flow;
  const busy = state.kind === "applying" || state.kind === "queued";
  const keep = {
    label: "Keep current audio",
    ...(busy && { disabledReason: "Wait for the update to save." }),
    onAction: () =>
      setDismissed({
        scope,
        versions: new Set([
          ...(acknowledged ?? []),
          ...segments.map(versionKey),
        ]),
      }),
  };
  const detail =
    state.kind === "reviewed"
      ? `Version ${state.preview.installed_version} → ${state.preview.target_version} · ${formatTimeShort(state.preview.duration_sec)} at ${formatTimeShort(state.preview.timeline_start)}. Same place and length.`
      : state.kind === "failed"
        ? state.detail
        : state.kind === "applying" || state.kind === "queued"
          ? "Wait for the update to save."
          : target
            ? "Review the selected copy."
            : "Select one copied clip to review.";
  useFrameAlert(
    FRAME_ALERT_PRIORITY.offer + 1,
    first
      ? {
          state: "needs-you",
          title:
            segments.length === 1
              ? `${first.name} has a newer version`
              : `${segments.length} segments have newer versions`,
          detail,
          action: target
            ? {
                label:
                  state.kind === "reviewed"
                    ? "Update selected clip"
                    : state.kind === "reviewing"
                      ? "Reviewing update…"
                      : busy
                        ? "Updating selected clip…"
                        : "Review update",
                onAction: () =>
                  void (state.kind === "reviewed"
                    ? flow.apply()
                    : flow.review()),
                disabledReason:
                  state.kind === "reviewing"
                    ? "Reviewing the selected clip."
                    : busy
                      ? "Wait for the update to save."
                      : undefined,
                focusKey: "segment-update",
                focusThen: "segment-update",
              }
            : keep,
          ...(target && { secondaryAction: keep }),
        }
      : null,
  );
  return null;
}
