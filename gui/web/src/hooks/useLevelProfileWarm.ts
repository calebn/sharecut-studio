import {
  createContext,
  createElement,
  type ReactNode,
  useContext,
  useMemo,
  useState,
} from "react";
import {
  cancelLevelProfile,
  type ProfileRate,
  type ProfileWarmOutcome,
  warmLevelProfile,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { randomUuid } from "../utils/randomUuid";
import { useTriggerEffect } from "./useTriggerEffect";

export const PROFILE_WARM_IDLE_MS = 3000;
export const PROFILE_WARM_RETRY_MS = 30_000;
const RATES = [16000, 8000] as const;
type Source = [trackId: string, path: string, mediaSeal: string];
type Unit = { key: string; trackId: string; sampleRate: ProfileRate };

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

type Outcome = ProfileWarmOutcome;
type PreparationPhase =
  | "waiting"
  | "running"
  | "activity"
  | "retrying"
  | "pausing"
  | "paused"
  | "retry";

export type ProfilePreparation = {
  phase: PreparationPhase;
  checked: number;
  total: number;
  unavailable: number;
  onPause: () => void;
  onResume: () => void;
  onRetry: () => void;
};

const ProfilePreparationContext = createContext<ProfilePreparation | null>(
  null,
);

export function ProfilePreparationProvider({
  enabled,
  recordingBusy,
  recordBusyNow,
  children,
}: {
  enabled: boolean;
  recordingBusy: boolean;
  recordBusyNow: () => boolean;
  children: ReactNode;
}) {
  const value = useLevelProfileWarm(enabled, recordingBusy, recordBusyNow);
  return createElement(ProfilePreparationContext.Provider, { value }, children);
}

export function useProfilePreparation() {
  return useContext(ProfilePreparationContext);
}

type Preparation = {
  path: string | null;
  sources: string;
  generation: number;
  paused: boolean;
  results: ReadonlyMap<string, Outcome>;
  active: string | null;
  /** A check that came back without a result waits to run again; `failed` when the request itself failed. */
  retry: { key: string; attempts: number; failed: boolean } | null;
};

function reconcile(
  previous: Preparation,
  path: string | null,
  sources: string,
  keys: Set<string>,
): Preparation {
  if (previous.path !== path) {
    return {
      path,
      sources,
      generation: previous.generation + 1,
      paused: false,
      results: new Map(),
      active: null,
      retry: null,
    };
  }
  return {
    ...previous,
    sources,
    results: new Map([...previous.results].filter(([key]) => keys.has(key))),
    active:
      previous.active && keys.has(previous.active) ? previous.active : null,
    retry:
      previous.retry && keys.has(previous.retry.key) ? previous.retry : null,
  };
}

// A request can still be decoding after the effect unmounts or switches projects.
type Flight = {
  path: string;
  key: string;
  operationId: string;
  owner: symbol;
  pending: Promise<ProfileWarmOutcome>;
  cancellationRequested: boolean;
};

let inFlight: Flight | null = null;

async function cancelFlight(flight: Flight): Promise<void> {
  if (flight.cancellationRequested) return;
  flight.cancellationRequested = true;
  // The cancel can arrive before the warm has acquired its slot. Retry briefly
  // against this operation alone, never forget the still-outstanding warm.
  for (let attempt = 0; attempt < 20 && inFlight === flight; attempt++) {
    if (await cancelLevelProfile(flight.path, flight.operationId)) return;
    if (inFlight !== flight) return;
    await new Promise<void>((resolve) => setTimeout(resolve, 100));
  }
}

/** Prepare one exact raw profile at a time, between foreground activity. */
export function useLevelProfileWarm(
  enabled: boolean,
  recordingBusy: boolean,
  recordBusyNow: () => boolean,
): ProfilePreparation | null {
  const [owner] = useState(() => Symbol("profile-preparation"));
  const projectPath = useDawStore((state) => state.projectPath);
  const sources = useDawStore(sourcesKey);
  const foregroundBusy = useDawStore(playbackOrJobBusy);
  const units = useMemo<Unit[]>(
    () =>
      (JSON.parse(sources) as Source[]).flatMap((source) =>
        RATES.map((sampleRate) => ({
          key: JSON.stringify([projectPath, source, sampleRate]),
          trackId: source[0],
          sampleRate,
        })),
      ),
    [projectPath, sources],
  );
  const [saved, setPreparation] = useState<Preparation>({
    path: projectPath,
    sources,
    generation: 0,
    paused: false,
    results: new Map(),
    active: null,
    retry: null,
  });
  let model = saved;
  if (model.path !== projectPath || model.sources !== sources) {
    model = reconcile(
      model,
      projectPath,
      sources,
      new Set(units.map((unit) => unit.key)),
    );
    setPreparation(model);
  }
  const eligible = enabled && Boolean(projectPath);
  const busy = recordingBusy || foregroundBusy;

  useTriggerEffect(() => {
    const flight = inFlight;
    if (
      flight?.owner === owner &&
      (!eligible ||
        busy ||
        model.paused ||
        !units.some((unit) => unit.key === flight.key))
    ) {
      void cancelFlight(flight);
    }
  }, [eligible, busy, model.paused, units, owner]);

  useTriggerEffect(
    () => () => {
      if (inFlight?.owner === owner) void cancelFlight(inFlight);
    },
    [owner],
  );

  useTriggerEffect(() => {
    const unit = units.find((item) => !model.results.has(item.key));
    if (
      !eligible ||
      busy ||
      model.paused ||
      model.active ||
      !projectPath ||
      !unit
    )
      return;
    const path = projectPath;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const attempts = model.retry?.key === unit.key ? model.retry.attempts : 0;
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
        recordBusyNow()
      )
        return;
      if (inFlight) {
        await inFlight.pending;
        schedule(PROFILE_WARM_IDLE_MS);
        return;
      }
      const operationId = randomUuid();
      const pending = warmLevelProfile(
        path,
        unit.trackId,
        unit.sampleRate,
        operationId,
      );
      const flight: Flight = {
        path,
        key: unit.key,
        owner,
        operationId,
        pending,
        cancellationRequested: false,
      };
      inFlight = flight;
      setPreparation((previous) => ({ ...previous, active: unit.key }));
      const outcome = await pending;
      if (inFlight === flight) inFlight = null;
      setPreparation((previous) => {
        if (
          previous.generation !== model.generation ||
          previous.active !== unit.key
        )
          return previous;
        if (outcome === "cancelled") {
          return { ...previous, active: null };
        }
        if ((outcome === "deferred" || outcome === "failed") && attempts < 2) {
          return {
            ...previous,
            active: null,
            retry: {
              key: unit.key,
              attempts: attempts + 1,
              failed: outcome === "failed",
            },
          };
        }
        const results = new Map(previous.results);
        results.set(unit.key, outcome);
        return { ...previous, results, active: null, retry: null };
      });
    };
    schedule(attempts ? PROFILE_WARM_RETRY_MS : PROFILE_WARM_IDLE_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [
    eligible,
    busy,
    projectPath,
    sources,
    units,
    model,
    recordBusyNow,
    owner,
  ]);

  const checked = [...model.results.values()].filter(
    (outcome) => outcome === "ready",
  ).length;
  const unavailable = model.results.size - checked;
  if (
    !eligible ||
    units.length === 0 ||
    (checked === units.length && unavailable === 0)
  )
    return null;
  // A retry speaks for the row only while its check is the next one to run.
  const next = units.find((unit) => !model.results.has(unit.key));
  const retry = model.retry?.key === next?.key ? model.retry : null;
  const phase: PreparationPhase = model.paused
    ? model.active
      ? "pausing"
      : "paused"
    : model.active
      ? "running"
      : model.results.size === units.length
        ? "retry"
        : busy
          ? "activity"
          : retry?.failed
            ? "retrying"
            : retry
              ? "activity"
              : "waiting";
  return {
    phase,
    checked,
    total: units.length,
    unavailable,
    onPause: () =>
      setPreparation((previous) => ({ ...previous, paused: true })),
    onResume: () =>
      setPreparation((previous) => ({ ...previous, paused: false })),
    onRetry: () =>
      setPreparation((previous) => ({
        ...previous,
        paused: false,
        results: new Map(
          [...previous.results].filter(([, outcome]) => outcome === "ready"),
        ),
        retry: null,
      })),
  };
}
