import {
  type ComponentType,
  useEffect,
  useState,
  useSyncExternalStore,
} from "react";
import { useDawStore } from "../../state/dawStore";
import { stageRoleOf, stagesForRole } from "../../state/stageRoutes";
import type { StageId, StageRole } from "../../types/stage";
import { isHostRole } from "../../utils/can";
import type { ViewAnchorAvailability } from "../edit/useViewAnchor";
import type { LoadFailure } from "./hostModels";

/** What the picker hands a stage; each takes the ones it needs. */
export type StageProps = {
  viewAnchor?: ViewAnchorAvailability;
  guestShare?: boolean;
  loadFailure?: LoadFailure | null;
};

/** What a stage opens: the stage itself, or a guest's own Deliver. */
export type StageView = StageId | "guestDeliver";

/**
 * Each stage's code is a file of its own, so a link that opens Review alone never
 * downloads Edit, Prepare, Record or Deliver (#6513, DA-01).
 */
const LOADERS: Record<StageView, () => Promise<ComponentType<StageProps>>> = {
  record: () => import("./RecordStage").then((m) => m.RecordStage),
  prepare: () => import("./PrepareStage").then((m) => m.PrepareStage),
  edit: () => import("../edit/EditWorkspace").then((m) => m.EditWorkspace),
  review: () => import("./ReviewHost").then((m) => m.ReviewHost),
  deliver: () => import("./DeliverStage").then((m) => m.DeliverStage),
  guestDeliver: () => import("./GuestDeliver").then((m) => m.GuestDeliver),
};

const RETRY_AFTER_MS = 1500;

const wait = (ms: number) =>
  new Promise<void>((done) => window.setTimeout(done, ms));

const loaded = new Map<StageView, ComponentType<StageProps>>();
const pending = new Map<StageView, Promise<void>>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

async function fetchStage(view: StageView): Promise<void> {
  try {
    // A dropped connection or a busy relay often passes, so one more try comes by itself.
    const stage = await LOADERS[view]().catch(() =>
      wait(RETRY_AFTER_MS).then(LOADERS[view]),
    );
    loaded.set(view, stage);
  } finally {
    pending.delete(view);
  }
  for (const listener of [...listeners]) listener();
}

/** Fetches a stage's code once; after a failure the next call asks again. */
function loadStage(view: StageView): Promise<void> {
  if (loaded.has(view)) return Promise.resolve();
  const running = pending.get(view) ?? fetchStage(view);
  pending.set(view, running);
  return running;
}

/** Fetches ahead of need. A failure is left for the stage's own load to report. */
export function prefetchStage(view: StageView): void {
  loadStage(view).catch(() => {});
}

export function stageViewOf(stage: StageId, role: StageRole): StageView {
  return stage === "deliver" && !isHostRole(role) ? "guestDeliver" : stage;
}

/** Fetches the rest of what a role can open, so a later switch does not wait. */
export function prefetchStagesFor(role: StageRole): void {
  for (const stage of stagesForRole(role))
    prefetchStage(stageViewOf(stage, role));
}

/** For tests and stories, which look at a stage in the moment they mount it. */
export async function loadAllStages(): Promise<void> {
  await Promise.all((Object.keys(LOADERS) as StageView[]).map(loadStage));
}

/** A stage's component once its code is here; `failed` when it could not be fetched. */
export function useStageCode(view: StageView): {
  Stage: ComponentType<StageProps> | undefined;
  failed: boolean;
} {
  const Stage = useSyncExternalStore(subscribe, () => loaded.get(view));
  const [failed, setFailed] = useState<StageView | null>(null);
  useEffect(() => {
    let current = true;
    loadStage(view).catch(() => {
      if (current) setFailed(view);
    });
    return () => {
      current = false;
      setFailed(null);
    };
  }, [view]);
  return { Stage, failed: failed === view };
}

/** Whether the open stage's code is here, for the frame, which measures what the stage shows. */
export function useOpenStageLoaded(): boolean {
  const view = useDawStore((s) =>
    stageViewOf(s.stage, stageRoleOf(s.guestMode)),
  );
  return useSyncExternalStore(subscribe, () => loaded.has(view));
}
