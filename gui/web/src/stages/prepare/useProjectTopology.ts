import { useEffect, useMemo, useSyncExternalStore } from "react";
import { loadProjectTopology, type TrackTopologyReport } from "../../api";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import type { TrackView } from "../../types/project";
import { withAbortTimeout } from "../../utils/abortTimeout";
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

type DawState = ReturnType<typeof useDawStore.getState>;

function topologyKey({ projectPath, project, pipelineJob }: DawState): string {
  const tracks = project?.tracks ?? [];
  const dialogueCount = tracks.filter(
    (track) => (track.role ?? "dialogue") === "dialogue",
  ).length;
  if (!projectPath || isShareProjectKey(projectPath) || dialogueCount < 2)
    return "";
  const done =
    pipelineJob?.status === "ok" || pipelineJob?.status === "error"
      ? `${pipelineJob.id}:${pipelineJob.status}`
      : "";
  return `${projectPath}#${dialogueMediaKey(tracks)}#${project?.history?.head_id ?? ""}#${done}`;
}

// The last report, kept while Prepare is closed. The server cannot stop a report it has
// started, so this page has one request out at a time: a change that arrives meanwhile is
// asked for after the answer, while Prepare is open (#6632).
type Held = {
  projectPath: string;
  key: string;
  report: TrackTopologyReport | null;
};
let held: Held = { projectPath: "", key: "", report: null };
let prepareOpen = false;
let asking = false;
const changes = listenerSet();
const getHeld = () => held;

const REPORT_TIMEOUT_MS = 600_000;

async function askUntilCurrent(): Promise<void> {
  if (asking) return;
  asking = true;
  while (prepareOpen) {
    const state = useDawStore.getState();
    const projectPath = state.projectPath;
    const key = topologyKey(state);
    if (!key || key === held.key) break;
    let changed = false;
    const unsubscribe = useDawStore.subscribe((now) => {
      changed ||= topologyKey(now) !== key;
    });
    const report = await withAbortTimeout(
      REPORT_TIMEOUT_MS,
      "The server didn't answer.",
      (signal) => loadProjectTopology(projectPath, { signal }),
    ).catch(() => null);
    unsubscribe();
    held = { projectPath, key: report && !changed ? key : "", report };
    changes.emit();
    if (!report && !changed) break;
  }
  asking = false;
}

/**
 * Host-only: load dialogue track topology for Prepare when at least two
 * dialogue tracks exist (#5839). Asks again when track media, history head, or
 * pipeline job completion changed since the last report, or after a failed one.
 */
export function useProjectTopology(): readonly TopologyCardModel[] {
  const projectPath = useDawStore((s) => s.projectPath);
  const tracks = useDawStore((s) => s.project?.tracks);
  const key = useDawStore(topologyKey);

  useEffect(() => {
    if (!key) return;
    prepareOpen = true;
    void askUntilCurrent();
    return () => {
      prepareOpen = false;
    };
  }, [key]);

  const last = useSyncExternalStore(changes.subscribe, getHeld);
  const report = key && last.projectPath === projectPath ? last.report : null;

  return useMemo(
    () => buildTopologyCards(report, tracks ?? []),
    [report, tracks],
  );
}
