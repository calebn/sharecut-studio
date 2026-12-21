import { useEffect, useRef, useState } from "react";
import {
  fetchVideoExportReadiness,
  type VideoExportReadinessResponse,
} from "../../api";
import { useModels } from "../../models";
import { useDawStore } from "../../state/dawStore";
import type { ProgramView } from "../../types/project.generated";
import { type ReadinessRow, readinessRows } from "./deliverLogic";
import {
  type VideoReadinessState,
  videoReadinessRow,
} from "./videoReadinessRow";

type ReadinessFetchResult = {
  readonly path: string;
  readonly video: ProgramView | null;
  readonly freshnessKey: string;
  readonly outcome: VideoExportReadinessResponse | "error";
};

function isHostVideoEpisode(
  enabled: boolean,
  videoCapability: boolean,
  projectPath: string,
  guestMode: string | null,
  video: ProgramView | null,
): boolean {
  return (
    enabled &&
    videoCapability &&
    guestMode === null &&
    (video?.cameras.length ?? 0) > 0 &&
    projectPath !== "" &&
    !projectPath.startsWith("share:") &&
    !projectPath.startsWith("record:")
  );
}

/**
 * Fetches `/api/video/export/readiness` only when `PODCAST_VIDEO` is enabled,
 * the open host project has cameras, and readiness checks are active.
 */
export function useDeliverVideoReadiness(
  projectPath: string | null | undefined,
  enabled: boolean,
  revisionKey = "",
): ReadinessRow | null {
  const videoCapability = useModels().video;
  const videoRef = useDawStore((s) => s.project?.video ?? null);
  const historyHeadId = useDawStore((s) => s.project?.history?.head_id ?? null);
  const renderRevision = useDawStore((s) => {
    const rs = s.project?.render_status;
    if (!rs) return "";
    return `${String(rs.needs_rerender)}:${String(rs.premix.exists)}:${String(rs.premix.mtime_sec ?? "")}`;
  });
  const guestMode = useDawStore((s) => s.guestMode);
  const cleanPath = (projectPath ?? "").trim();
  const active = isHostVideoEpisode(
    enabled,
    videoCapability,
    cleanPath,
    guestMode,
    videoRef,
  );
  const freshnessKey = `${revisionKey}|${historyHeadId ?? ""}|${renderRevision}`;

  const [result, setResult] = useState<ReadinessFetchResult | null>(null);
  const reqIdRef = useRef(0);

  useEffect(() => {
    if (!active) return;
    const reqId = reqIdRef.current + 1;
    reqIdRef.current = reqId;
    const controller = new AbortController();
    fetchVideoExportReadiness({
      projectPath: cleanPath,
      signal: controller.signal,
    }).then(
      (outcome) => {
        if (reqIdRef.current !== reqId || controller.signal.aborted) return;
        setResult({
          path: cleanPath,
          video: videoRef,
          freshnessKey,
          outcome,
        });
      },
      () => {
        if (reqIdRef.current !== reqId || controller.signal.aborted) return;
        setResult({
          path: cleanPath,
          video: videoRef,
          freshnessKey,
          outcome: "error",
        });
      },
    );
    return () => {
      reqIdRef.current += 1;
      controller.abort();
    };
  }, [active, cleanPath, videoRef, freshnessKey]);

  if (!active) return null;
  const state: VideoReadinessState =
    result !== null &&
    result.path === cleanPath &&
    result.video === videoRef &&
    result.freshnessKey === freshnessKey
      ? result.outcome
      : "loading";
  return videoReadinessRow(state);
}

/** Combine Deliver stage audio/editorial readiness rows with the video readiness row. */
export function useReadinessRows(
  facts: Parameters<typeof readinessRows>[0],
  projectPath: string | null | undefined,
  enabled: boolean,
  options: { editorOnly: boolean; exportPhase?: string },
): ReadinessRow[] {
  const revisionKey = `${options.exportPhase ?? ""}:${String(facts.mixUpToDate)}:${String(facts.measuredLufs ?? "")}`;
  const videoRow = useDeliverVideoReadiness(
    projectPath,
    enabled && !options.editorOnly,
    revisionKey,
  );
  const baseRows = readinessRows(facts, { editorOnly: options.editorOnly });
  return videoRow ? [...baseRows, videoRow] : baseRows;
}
