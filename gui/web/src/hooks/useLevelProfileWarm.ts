import { useRef } from "react";
import { hostFetch } from "../api/documentTransport";
import { useRecordHostStore } from "../record/hostStore";
import { useDawStore } from "../state/dawStore";
import type { ProfileWarmResult } from "../types/api.generated";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { useTriggerEffect } from "./useTriggerEffect";

export const PROFILE_WARM_IDLE_MS = 3000;
export const PROFILE_WARM_RETRY_MS = 30_000;
const RATES = [16000, 8000] as const;
type Rate = (typeof RATES)[number];
type WarmStatus = ProfileWarmResult["status"];
type Source = [trackId: string, path: string, mediaSeal: string];
type Unit = { key: string; trackId: string; sampleRate: Rate };

function sourcesKey(state: ReturnType<typeof useDawStore.getState>): string {
  const sources: Source[] = [];
  for (const track of state.project?.tracks ?? []) {
    if (track.role === "dialogue" && track.media_path) {
      sources.push([track.id, track.media_path, track.range_media_seal ?? ""]);
    }
  }
  return JSON.stringify(sources.sort((a, b) => a[0].localeCompare(b[0])));
}

function playbackOrJobBusy(state: ReturnType<typeof useDawStore.getState>) {
  return (
    state.guestMode !== null ||
    state.isPlaying ||
    state.sourcePreview !== null ||
    state.renderPreviewBusy ||
    isPipelineSlotBusy(state.pipelineJob) ||
    isPipelineSlotBusy(state.activityJob)
  );
}

function recordBusy(state: ReturnType<typeof useRecordHostStore.getState>) {
  return (
    state.startPending ||
    state.preRoll !== null ||
    state.endingRoom ||
    state.snapshot?.state === "recording" ||
    state.snapshot?.state === "paused"
  );
}

// A request can still be decoding after the effect unmounts or switches projects.
let inFlight: Promise<WarmStatus> | null = null;

async function warm(path: string, unit: Unit): Promise<WarmStatus> {
  try {
    const query = new URLSearchParams({ path });
    const response = await hostFetch(`/api/level-profile/warm?${query}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        track_id: unit.trackId,
        sample_rate: unit.sampleRate,
      }),
    });
    if (!response.ok) return "deferred";
    const result: { status?: unknown } = await response.json();
    return result.status === "ready" || result.status === "unavailable"
      ? result.status
      : "deferred";
  } catch {
    return "deferred";
  }
}

/** Prepare one exact raw profile at a time, between foreground activity. */
export function useLevelProfileWarm(
  enabled: boolean,
  keeperBusy: boolean,
): void {
  const projectPath = useDawStore((state) => state.projectPath);
  const sources = useDawStore(sourcesKey);
  const foregroundBusy = useDawStore(playbackOrJobBusy);
  const recording = useRecordHostStore(recordBusy);
  const completed = useRef(new Set<string>());

  useTriggerEffect(() => {
    const units: Unit[] = (JSON.parse(sources) as Source[]).flatMap((source) =>
      RATES.map((sampleRate) => ({
        key: JSON.stringify([projectPath, source, sampleRate]),
        trackId: source[0],
        sampleRate,
      })),
    );
    const done = completed.current;
    const keys = new Set(units.map((unit) => unit.key));
    for (const key of done) {
      if (!keys.has(key)) done.delete(key);
    }
    if (!enabled || keeperBusy || foregroundBusy || recording || !projectPath)
      return;
    const path = projectPath;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;
    const schedule = (delay: number) => {
      if (!cancelled) timer = setTimeout(() => void run(), delay);
    };
    const run = async () => {
      const state = useDawStore.getState();
      if (
        cancelled ||
        state.projectPath !== path ||
        sourcesKey(state) !== sources ||
        playbackOrJobBusy(state) ||
        recordBusy(useRecordHostStore.getState())
      )
        return;
      const unit = units.find((item) => !done.has(item.key));
      if (!unit) return;
      if (inFlight) {
        await inFlight;
        schedule(PROFILE_WARM_IDLE_MS);
        return;
      }
      const pending = warm(path, unit);
      inFlight = pending;
      const status = await pending;
      inFlight = null;
      if (status === "ready" || status === "unavailable") {
        if (
          sourcesKey(useDawStore.getState()) === sources &&
          useDawStore.getState().projectPath === path
        )
          done.add(unit.key);
        attempts = 0;
        schedule(PROFILE_WARM_IDLE_MS);
      } else if (++attempts < 3) {
        schedule(PROFILE_WARM_RETRY_MS);
      }
    };
    schedule(PROFILE_WARM_IDLE_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [enabled, keeperBusy, foregroundBusy, recording, projectPath, sources]);
}
