import { useEffect, useState } from "react";
import {
  isDamagedSegment,
  loadSegmentDrift,
  loadSegments,
  type SegmentDriftRow,
  type SegmentListRow,
} from "../../api";
import { LIBRARY_CHANGED_EVENT } from "../../segments/libraryChanged";
import { useDaw } from "../../state/useDaw";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";

type NewerSegment = { id: string; name: string; version: number };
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
    found.set(row.id, { id: row.id, name: row.name, version: row.version });
  }
  return [...found.values()].sort((a, b) => a.id.localeCompare(b.id));
}

export function SegmentDriftNotice({ guestShare }: { guestShare: boolean }) {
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
  useFrameAlert(
    FRAME_ALERT_PRIORITY.offer + 1,
    first
      ? {
          state: "needs-you",
          title:
            segments.length === 1
              ? `${first.name} has a newer version`
              : `${segments.length} segments have newer versions`,
          detail: "This episode keeps its inserted audio.",
          action: {
            label: "Keep current audio",
            onAction: () =>
              setDismissed({
                scope,
                versions: new Set([
                  ...(acknowledged ?? []),
                  ...segments.map(versionKey),
                ]),
              }),
          },
        }
      : null,
  );
  return null;
}
