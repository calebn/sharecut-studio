import { useEffect, useMemo, useState } from "react";
import { loadProjectTopology, type TrackTopologyReport } from "../../api";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import type { TrackView } from "../../types/project";
import { isAbortError } from "../../utils/apiError";
import { buildTopologyCards, type TopologyCardModel } from "./topologyModel";

function dialogueMediaKey(tracks: readonly TrackView[]): string {
  return tracks
    .filter((track) => (track.role ?? "dialogue") === "dialogue")
    .map(
      (track) =>
        `${track.id}=${track.range_media_seal ?? ""}:${track.media_path ?? ""}:${track.duration_sec ?? ""}:${track.timeline_empty ? 1 : 0}`,
    )
    .sort()
    .join("|");
}

function terminalJobKey(): string {
  return "";
}

/**
 * Host-only: load dialogue track topology for Prepare when at least two
 * dialogue tracks exist (#5839). Refreshes when track media, history head, or
 * pipeline job completion changes.
 */
export function useProjectTopology(): readonly TopologyCardModel[] {
  const projectPath = useDawStore((s) => s.projectPath);
  const project = useDawStore((s) => s.project);
  const job = useDawStore((s) => s.pipelineJob);
  const tracks = project?.tracks ?? [];
  const dialogueCount = tracks.filter(
    (track) => (track.role ?? "dialogue") === "dialogue",
  ).length;
  const mediaKey = dialogueMediaKey(tracks);
  const historyHead = project?.history?.head_id ?? "";
  const jobDoneKey =
    job && (job.status === "ok" || job.status === "error")
      ? `${job.id}:${job.status}`
      : terminalJobKey();

  const [report, setReport] = useState<TrackTopologyReport | null>(null);

  useEffect(() => {
    if (!projectPath || isShareProjectKey(projectPath) || dialogueCount < 2) {
      setReport(null);
      return;
    }
    const controller = new AbortController();
    void loadProjectTopology(projectPath, { signal: controller.signal })
      .then((next) => {
        if (!controller.signal.aborted) setReport(next);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        setReport(null);
      });
    return () => controller.abort();
  }, [projectPath, dialogueCount, mediaKey, historyHead, jobDoneKey]);

  return useMemo(
    () => buildTopologyCards(report, project?.tracks ?? []),
    [report, project?.tracks],
  );
}
