import { useEffect, useMemo, useRef, useState } from "react";
import { fetchVideoManifest, type VideoManifestResponse } from "../api";
import { useFullHdPreviews } from "../video/fullHdPreviewPref";
import type { MonitorSlotMediaInput } from "../video/monitorSlotMedia";
import type { OverlayClips } from "../video/overlayClips";
import type { VideoPrepareModel } from "./useVideoPrepare";

/** The parts of the files that *clips* play, as text; empty without b-roll. */
function partsOf(clips: OverlayClips): string {
  return Object.values(clips)
    .map(({ quickFp, timeline }) => {
      const seconds = timeline.spans.flatMap(([start, end, , from, rate]) => [
        from.toFixed(3),
        (from + (end - start) * rate).toFixed(3),
      ]);
      return [quickFp, ...seconds].join(" ");
    })
    .sort()
    .join("\n");
}

/**
 * What plays each b-roll overlay, by overlay, once the host has made previews of its file.
 * The host makes them in the same build as the cameras', which *prepare* follows.
 */
export function useClipPreviews({
  projectPath,
  clips: latestClips,
  prepare: { askAgain, cameras: rows },
  reloadEpoch,
  phone = false,
}: {
  readonly projectPath: string;
  readonly clips: OverlayClips;
  readonly prepare: Pick<VideoPrepareModel, "askAgain" | "cameras">;
  /** Reads what the host has again when it changes. */
  readonly reloadEpoch: number;
  /** Plays the smallest files, as a phone does its cameras. */
  readonly phone?: boolean;
}): ReadonlyMap<string, MonitorSlotMediaInput> {
  const fullHd = useFullHdPreviews();
  const tier = phone
    ? "proxy_360p"
    : fullHd
      ? "proxy_1080p_local"
      : "proxy_540p";
  // As text, so that an edit elsewhere leaves the videos that play alone.
  const clipsText = JSON.stringify(latestClips);
  const clips = useMemo(
    () => JSON.parse(clipsText) as OverlayClips,
    [clipsText],
  );
  const parts = partsOf(clips);
  /** By project and file. */
  const [manifests, setManifests] = useState<
    Readonly<Record<string, VideoManifestResponse>>
  >({});
  /** What the host said when each was read; empty while a read is under way or failed. */
  const readAsOf = useRef<Record<string, string>>({});

  useEffect(() => {
    if (parts !== "") askAgain();
  }, [askAgain, parts, projectPath, reloadEpoch]);

  useEffect(() => {
    const files = new Set(Object.values(clips).map(({ quickFp }) => quickFp));
    const controller = new AbortController();
    const { signal } = controller;
    for (const { quick_fp: fp, done, total, dropped } of rows) {
      if (!files.has(fp)) continue; // A camera's: the monitor reads those.
      const key = fileKey(projectPath, fp);
      const last = readAsOf.current[key];
      // The list can hold parts that the show no longer uses, so its length says nothing.
      const asOf = [reloadEpoch, done, total, dropped, parts].join(" ");
      if (last === undefined ? done === 0 : last === asOf) continue;
      readAsOf.current[key] = "";
      fetchVideoManifest(projectPath, fp, signal).then(
        (manifest) => {
          if (signal.aborted) return;
          readAsOf.current[key] = asOf;
          setManifests((prev) => ({ ...prev, [key]: manifest }));
        },
        () => undefined, // Read again with the next answer that comes while it builds.
      );
    }
    return () => controller.abort();
  }, [clips, parts, projectPath, reloadEpoch, rows]);

  return useMemo(
    () =>
      new Map(
        Object.entries(clips).flatMap(([id, { quickFp, timeline }]) => {
          const manifest = manifests[fileKey(projectPath, quickFp)];
          if (!manifest) return [];
          const entry: MonitorSlotMediaInput = {
            quickFp,
            manifest,
            still: null,
            tierDecision: { tier },
            timeline,
          };
          return [[id, entry] as const];
        }),
      ),
    [clips, manifests, projectPath, tier],
  );
}

function fileKey(projectPath: string, quickFp: string): string {
  return `${projectPath}\0${quickFp}`;
}
