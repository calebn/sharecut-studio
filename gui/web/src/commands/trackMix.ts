import {
  muteAnnouncement,
  SAVED_MUTE_READ_ONLY,
} from "../tracks/trackMuteCopy";

export { SAVED_MUTE_READ_ONLY } from "../tracks/trackMuteCopy";

import { setTrackFaderCommand, setTrackMuteCommand } from "../api";
import { endPreview, showPreview } from "../document/applyDocumentUpdate";
import { documentAuthority } from "../document/authorityState";
import { patchTrackMix } from "../document/projectPatch";
import { useDawStore } from "../state/dawStore";
import {
  documentActivityBusy,
  subscribeDocumentActivity,
} from "../state/documentSendOrder";
import type { ProjectView, TrackView } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { clampFaderDb, trackFaderDb } from "../utils/audio";
import { toastCopy } from "../utils/toastCatalog";
import { evaluateWhen } from "./context";
import { registerCommand } from "./execute";
import { resolveTrackId, resolveTrackIds } from "./targets";
import type { ExecuteResult } from "./types";

/**
 * A volume change waits this long for the next one, so a held arrow key or
 * a click then double-click saves one volume (one undo step), not dozens.
 */
export const VOLUME_SAVE_DELAY_MS = 300;

type MixField = "fader_db" | "muted";
type MixValue = number | boolean;

const SEND: Record<
  MixField,
  (projectPath: string, ids: string[], value: MixValue) => Promise<unknown>
> = {
  fader_db: (path, [id], value) =>
    setTrackFaderCommand(path, id!, Number(value)),
  muted: (path, [id, ...more], value) =>
    more.length
      ? setTrackMuteCommand(path, id!, Boolean(value), more)
      : setTrackMuteCommand(path, id!, Boolean(value)),
};

/**
 * One saved field of one track. Its newest value is shown at once, as a
 * preview draft over every server snapshot; only the latest value of a burst
 * is sent.
 */
interface MixLane {
  projectPath: string;
  trackId: string;
  field: MixField;
  /** Shared by the lanes whose newest value goes in one command, as one undo step. */
  together?: symbol;
  /** The saved value a failure reverts to. */
  confirmed: MixValue;
  /** Newest value, not sent yet. */
  latest?: MixValue;
  /** Value being sent. */
  inFlight?: MixValue;
  /** Value the host queued behind another command, until a send is saved. */
  queued?: MixValue;
  /** Holds this lane's preview draft, so no other lane clears it. */
  owner: symbol;
  scheduled: boolean;
  timer?: ReturnType<typeof setTimeout>;
  waiters: Array<(result: ExecuteResult) => void>;
}

const lanes = new Map<string, MixLane>();
const laneListeners = new Set<() => void>();
/** Mix sends go one at a time, so two never overlap on the server. */
let sendChain: Promise<void> = Promise.resolve();
let pageHooked = false;

function readField(
  project: ProjectView | null,
  trackId: string,
  field: MixField,
): MixValue | undefined {
  const track = project?.tracks.find((t) => t.id === trackId);
  if (!track) {
    return undefined;
  }
  return field === "muted" ? track.muted : trackFaderDb(track);
}

function fieldsOf(
  field: MixField,
  value: MixValue,
): Partial<Pick<TrackView, MixField>> {
  return field === "muted"
    ? { muted: Boolean(value) }
    : { fader_db: Number(value) };
}

function pendingValue(lane: MixLane): MixValue | undefined {
  if (lane.latest !== undefined) {
    return lane.latest;
  }
  return lane.inFlight ?? lane.queued;
}

function laneIsIdle(lane: MixLane): boolean {
  return (
    pendingValue(lane) === undefined &&
    !lane.scheduled &&
    lane.timer === undefined
  );
}

function notifyLanes(): void {
  for (const listener of [...laneListeners]) listener();
}

export function subscribeMixLanes(listener: () => void): () => void {
  laneListeners.add(listener);
  return () => {
    laneListeners.delete(listener);
  };
}

export function hasPendingMixEdit(): boolean {
  for (const lane of lanes.values()) {
    if (!laneIsIdle(lane)) {
      return true;
    }
  }
  return false;
}

/** A mix change the server hasn't mixed yet leaves the premix behind. */
function markPremixBehind(project: ProjectView): ProjectView {
  const premix = project.render_status.premix;
  if (!premix.exists || premix.stale_vs_mix) {
    return project;
  }
  return {
    ...project,
    render_status: {
      ...project.render_status,
      premix: { ...premix, stale_vs_mix: true },
    },
  };
}

/** `project` with the lane's unsaved value laid over it. */
function withPending(project: ProjectView, lane: MixLane): ProjectView {
  const value = pendingValue(lane);
  if (value === undefined) {
    return project;
  }
  let shown = project;
  if (readField(shown, lane.trackId, lane.field) !== value) {
    shown = patchTrackMix(shown, lane.trackId, fieldsOf(lane.field, value));
  }
  return value === lane.confirmed ? shown : markPremixBehind(shown);
}

/** Show the lane's unsaved value over whatever the server last sent. */
function showPending(key: string, lane: MixLane): void {
  if (lane.projectPath !== useDawStore.getState().projectPath) {
    return;
  }
  const apply = (project: ProjectView) => withPending(project, lane);
  showPreview(key, lane.owner, apply, apply, () => true);
}

/** Drop an idle lane and its preview. */
function settle(key: string, lane: MixLane): void {
  if (!laneIsIdle(lane) || lanes.get(key) !== lane) {
    return;
  }
  lanes.delete(key);
  endPreview(key, lane.owner);
  notifyLanes();
}

function releaseQueuedWhenSaved(key: string, lane: MixLane): void {
  let sawActivity = documentActivityBusy(lane.projectPath);
  const stop = subscribeDocumentActivity(() => {
    if (lane.queued === undefined || lanes.get(key) !== lane) {
      stop();
      return;
    }
    if (documentActivityBusy(lane.projectPath)) {
      sawActivity = true;
      return;
    }
    const landed =
      readField(documentAuthority.project, lane.trackId, lane.field) ===
      lane.queued;
    if (!sawActivity && !landed) {
      return;
    }
    stop();
    lane.queued = undefined;
    if (laneIsIdle(lane)) {
      settle(key, lane);
    } else {
      notifyLanes();
    }
  });
}

function schedule(lane: MixLane): void {
  if (lane.scheduled || lane.inFlight !== undefined) {
    return;
  }
  lane.scheduled = true;
  sendChain = sendChain.then(() => sendLatest(lane));
}

/** Put back the saved value, unless a newer change is on its way or someone else's replaced ours. */
function revert(key: string, lane: MixLane, value: MixValue): void {
  if (lane.latest !== undefined) {
    return;
  }
  const { trackId, field } = lane;
  endPreview(key, lane.owner, (project) =>
    readField(project, trackId, field) === value
      ? patchTrackMix(
          project,
          trackId,
          fieldsOf(
            field,
            readField(documentAuthority.project, trackId, field) ??
              lane.confirmed,
          ),
        )
      : project,
  );
}

async function sendLatest(lane: MixLane): Promise<void> {
  lane.scheduled = false;
  const value = lane.latest;
  const group = [...lanes].filter(
    ([, other]) =>
      other === lane ||
      (lane.together !== undefined &&
        other.together === lane.together &&
        other.latest === value),
  );
  const waiters = group.flatMap(([, one]) => one.waiters);
  for (const [, one] of group) {
    one.latest = undefined;
    one.waiters = [];
  }
  let result: ExecuteResult = { status: "ok" };
  try {
    if (value === undefined) {
      return;
    }
    // A burst that ended where it began has nothing to save.
    const changed = group.filter(
      ([, one]) => value !== (one.queued ?? one.confirmed),
    );
    if (!changed.length) {
      return;
    }
    for (const [, one] of changed) {
      one.inFlight = value;
    }
    try {
      const reply = (await SEND[lane.field](
        lane.projectPath,
        changed.map(([, one]) => one.trackId),
        value,
      )) as { queued?: boolean } | null;
      for (const [at, one] of changed) {
        one.inFlight = undefined;
        if (reply?.queued === true) {
          one.queued = value;
          releaseQueuedWhenSaved(at, one);
        } else {
          one.confirmed = value;
          one.queued = undefined;
        }
      }
    } catch (e) {
      const reason = errorMessage(e);
      result = { status: "disabled", reason, told: true };
      for (const [at, one] of changed) {
        one.inFlight = undefined;
        revert(at, one, value);
      }
      useDawStore
        .getState()
        .announceStatus(toastCopy("action.failed", "Mix change", reason), {
          tone: "error",
        });
    }
  } finally {
    for (const resolve of waiters) {
      resolve(result);
    }
    for (const [at, one] of group) {
      if (one.latest !== undefined && one.timer === undefined) {
        schedule(one);
      }
      if (one.latest !== undefined) {
        showPending(at, one);
      }
      settle(at, one);
    }
  }
}

/**
 * Save one mix field: show it at once, then send it. Resolves once this
 * value (or a newer one that replaced it) has been sent.
 */
function commitMixField(
  trackId: string,
  field: MixField,
  value: MixValue,
  { delayMs = 0, together }: { delayMs?: number; together?: symbol } = {},
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const projectPath = s.projectPath;
  const key = `${projectPath}\0${trackId}\0${field}`;
  let lane = lanes.get(key);
  if (!lane) {
    lane = {
      projectPath,
      trackId,
      field,
      confirmed: readField(s.projectEditBasis(), trackId, field) ?? value,
      owner: Symbol(key),
      scheduled: false,
      waiters: [],
    };
    lanes.set(key, lane);
  }
  const current = lane;
  const previous = current.latest;
  current.latest = value;
  current.together = together;
  const done = new Promise<ExecuteResult>((resolve) => {
    current.waiters.push(resolve);
  });
  try {
    showPending(key, current);
  } catch (e) {
    current.latest = previous;
    current.waiters.pop();
    settle(key, current);
    throw e;
  }
  if (current.timer !== undefined) {
    clearTimeout(current.timer);
    current.timer = undefined;
  }
  if (delayMs > 0) {
    current.timer = setTimeout(() => {
      current.timer = undefined;
      schedule(current);
    }, delayMs);
  } else {
    schedule(current);
  }
  notifyLanes();
  return done;
}

/**
 * Send every waiting mix change now and wait for them, so a following undo,
 * redo or page close doesn't overtake or drop a volume still in its delay.
 */
export async function flushPendingMix(): Promise<void> {
  for (const lane of lanes.values()) {
    if (lane.timer !== undefined) {
      clearTimeout(lane.timer);
      lane.timer = undefined;
      schedule(lane);
    }
  }
  let chain: Promise<void>;
  do {
    chain = sendChain;
    await chain;
  } while (chain !== sendChain);
}

/** Tests only: forget every lane and timer. */
export function _resetMixLanesForTests(): void {
  for (const [key, lane] of lanes) {
    if (lane.timer !== undefined) {
      clearTimeout(lane.timer);
    }
    endPreview(key, lane.owner);
  }
  lanes.clear();
  sendChain = Promise.resolve();
  notifyLanes();
}

function hookPageHide(): void {
  if (pageHooked || typeof window === "undefined") {
    return;
  }
  pageHooked = true;
  window.addEventListener("pagehide", () => {
    void flushPendingMix();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      void flushPendingMix();
    }
  });
}

const listed = (ids: readonly string[]) =>
  ids.map(
    (id): Pick<TrackView, "id"> & Partial<TrackView> =>
      useDawStore.getState().project?.tracks.find((t) => t.id === id) ?? { id },
  );

function setListenMutes(ids: readonly string[], muted: boolean): void {
  const s = useDawStore.getState();
  s.setViewerMuteMap({
    ...s.viewerMute,
    ...Object.fromEntries(ids.map((id) => [id, muted])),
  });
}

/** Mute the tracks for this listener only, or unmute them when none of them plays. */
function toggleListenMute(ids: readonly string[]): ExecuteResult {
  const s = useDawStore.getState();
  const theirs = listed(ids).filter((track) => !track.muted);
  if (!theirs.length) {
    s.announceStatus(SAVED_MUTE_READ_ONLY, { tone: "error" });
    return { status: "disabled", reason: SAVED_MUTE_READ_ONLY, told: true };
  }
  const muted = theirs.some((track) => !s.viewerMute[track.id]);
  setListenMutes(
    theirs.map((track) => track.id),
    muted,
  );
  s.announceStatus(muteAnnouncement(theirs, muted, "listen"), { toast: false });
  return { status: "ok" };
}

/** Mute the tracks in the saved mix, or unmute them when none of them plays: one undo step. */
async function toggleMixMute(ids: readonly string[]): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const known = new Set(s.project?.tracks.map((t) => t.id));
  const tracks = listed(ids.filter((id) => known.has(id)));
  if (!tracks.length) {
    return { status: "disabled", reason: "Unknown track" };
  }
  const muted = tracks.some((t) => !t.muted && !s.viewerMute[t.id]);
  // A listen-only mute left from a session or a followed guest goes too.
  const leftover = tracks.filter((t) => s.viewerMute[t.id]).map((t) => t.id);
  if (leftover.length) {
    setListenMutes(leftover, false);
  }
  const changed = tracks.filter((t) => Boolean(t.muted) !== muted);
  if (!changed.length) {
    s.announceStatus(muteAnnouncement(tracks, false, "listen"), {
      toast: false,
    });
    return { status: "ok" };
  }
  const epoch = s.projectEpoch;
  const together = Symbol("mute");
  const results = await Promise.all(
    changed.map((t) => commitMixField(t.id, "muted", muted, { together })),
  );
  const failed = results.find((result) => result.status !== "ok");
  if (!failed && useDawStore.getState().projectEpoch === epoch) {
    useDawStore
      .getState()
      .announceStatus(muteAnnouncement(tracks, muted, "mix"), { toast: false });
  }
  return failed ?? { status: "ok" };
}

/**
 * Track mix commands (#386). M is the saved mix mute for the host and editors
 * and a listen-only mute for everyone else; volume is saved and editor-only.
 * Solo (track.soloToggle) stays listen-only for everyone.
 */
export function registerTrackMixCommands(): void {
  hookPageHide();

  registerCommand("track.muteToggle", (args, ctx) => {
    const ids = resolveTrackIds(args);
    return ids.length === 0
      ? { status: "disabled", reason: "No track selected" }
      : evaluateWhen("canEditMix", ctx).ok
        ? toggleMixMute(ids)
        : toggleListenMute(ids);
  });

  registerCommand("track.setVolume", async (args, ctx) => {
    const trackId = resolveTrackId(args);
    if (!trackId) {
      return { status: "disabled", reason: "No track selected" };
    }
    if (typeof args.db !== "number" || !Number.isFinite(args.db)) {
      return { status: "disabled", reason: "Volume must be a number of dB" };
    }
    const gate = evaluateWhen("canEditMix", ctx);
    if (!gate.ok) {
      return { status: "disabled", reason: gate.reason };
    }
    return commitMixField(trackId, "fader_db", clampFaderDb(args.db), {
      delayMs: VOLUME_SAVE_DELAY_MS,
    });
  });
}
