import { useEffect, useMemo, useSyncExternalStore } from "react";
import { loadProjectTopology, type TrackTopologyReport } from "../../api";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import type { TrackView } from "../../types/project";
import { listenerSet } from "../../waveform/listenerSet";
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

// The last report, kept while Prepare is closed. The server cannot stop a report it has
// started, so this page has one request out at a time and never aborts it: a change that
// arrives meanwhile is asked for once, after the answer (#6632).
type Ask = { projectPath: string; key: string };
type Entry = Ask & { report: TrackTopologyReport | null };
let entry: Entry = { projectPath: "", key: "", report: null };
let wanted: Ask | null = null;
let asking = false;
const changes = listenerSet();

function commit(next: Entry): void {
  entry = next;
  changes.emit();
}

function answers(held: Entry, ask: Ask): boolean {
  return held.projectPath === ask.projectPath && held.key === ask.key;
}

async function askUntilCurrent(): Promise<void> {
  if (asking) return;
  asking = true;
  while (wanted && !answers(entry, wanted)) {
    const ask = wanted;
    const report = await loadProjectTopology(ask.projectPath).catch(() => null);
    if (!report && wanted === ask) wanted = null;
    commit({ ...ask, key: report ? ask.key : "", report });
  }
  asking = false;
}

const getSnapshot = () => entry;

/**
 * Host-only: load dialogue track topology for Prepare when at least two
 * dialogue tracks exist (#5839). Asks again when track media, history head, or
 * pipeline job completion changed since the last report, or after a failed one.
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
      : "";

  const active =
    Boolean(projectPath) &&
    !isShareProjectKey(projectPath) &&
    dialogueCount >= 2;
  const key = `${mediaKey}#${historyHead}#${jobDoneKey}`;

  useEffect(() => {
    if (!active) return;
    wanted = { projectPath, key };
    void askUntilCurrent();
  }, [active, projectPath, key]);

  const held = useSyncExternalStore(changes.subscribe, getSnapshot);
  const report =
    active && held.projectPath === projectPath ? held.report : null;

  return useMemo(
    () => buildTopologyCards(report, project?.tracks ?? []),
    [report, project?.tracks],
  );
}
