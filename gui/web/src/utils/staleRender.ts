import type { ProjectView } from "../types/project";
import { plural } from "./format";
import { projectHasSourceAudio } from "./projectMedia";

/** Mix-freshness copy shared by the transport pill, status bar and phone chip. */
export const MIX_STALE_LABEL = "Mix out of date";
/** The automatic rebuild gave up; the edited stems keep playing meanwhile. */
export const MIX_FAILED_LABEL = "Couldn't update mix";
export const MIX_UPDATING_LABEL = "Updating mix";
export const MIX_FRESH_LABEL = "Mix up to date";
/** Shown until the project has loaded: freshness is unknown, so never claim it. */
export const MIX_CHECKING_LABEL = "Checking mix…";
/** Nothing is rendered, so Full mix plays nothing. Shown in place of the stale label. */
export const MIX_MISSING_LABEL = "No mix yet";

export type RenderInvalidationReason =
  | "cut"
  | "clip"
  | "envelope"
  | "fx"
  | "gain"
  | "mute"
  | "other";

export type RenderInvalidationView = {
  id: string;
  track_ids: string[];
  timeline_start: number | null;
  timeline_end: number | null;
  reason: RenderInvalidationReason | (string & {});
  at: string;
};

export type StaleRenderBreakdown = {
  stale: boolean;
  staleTrackIds: string[];
  premixMissing: boolean;
  premixStaleVsStems: boolean;
  /** Track volume, mute or staging gain changed since the premix was mixed. */
  premixStaleVsMix: boolean;
  /** Mix mode would play an old or missing premix (any of the three above). */
  premixBehind: boolean;
  /** A render-preview would change something: stale stems, an old premix, or needs_rerender. Reconcile alone does not count. */
  renderBehind: boolean;
  reconcileStale: boolean;
  reconcilePending: boolean;
  invalidations: RenderInvalidationView[];
  /** Tracks with a whole-track (non-regional) invalidation. */
  wholeTrackIds: string[];
  /** Tracks that only have regional bands (no whole-track cause). */
  regionalOnlyTrackIds: string[];
  /** True when every stale dialogue stem has a whole-track cause (or no invalidations). */
  allStaleAreWholeTrack: boolean;
  /** One-line summary for title / aria. */
  summary: string;
  /** What the status label leaves unsaid: the summary without the missing-mix clause. */
  detail: string | null;
};

export function guestMixBehind(project: ProjectView): boolean {
  return project.render_status.premix.is_stale === true;
}

/** The host is rebuilding the premix a live guest hears: shown as "Updating mix". */
export function guestMixRebuilding(
  project: ProjectView,
  nowSec: number = Date.now() / 1000,
): boolean {
  const premix = project.render_status.premix;
  return (
    premix.rebuilding === true &&
    (premix.rebuilding_until === undefined || premix.rebuilding_until > nowSec)
  );
}

/** The status pill and chip text for a stale breakdown: no mix, or an old one. */
export function staleMixLabel(
  breakdown: Pick<StaleRenderBreakdown, "premixMissing">,
): string {
  return breakdown.premixMissing ? MIX_MISSING_LABEL : MIX_STALE_LABEL;
}

const REASON_LABEL: Record<string, string> = {
  cut: "Cut",
  clip: "Clip",
  envelope: "Envelope",
  fx: "FX",
  gain: "Gain",
  mute: "Mute",
  other: "Other",
};

export function reasonChipLabel(reason: string): string {
  return REASON_LABEL[reason] ?? reason;
}

/** Chip text for a track with only regional (non-whole-track) invalidations. */
export const REGIONAL_CHIP_LABEL = "Some regions";

function readInvalidations(project: ProjectView): RenderInvalidationView[] {
  const raw = (
    project.render_status as { invalidations?: RenderInvalidationView[] }
  ).invalidations;
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter(
    (inv) =>
      inv &&
      typeof inv.id === "string" &&
      Array.isArray(inv.track_ids) &&
      inv.track_ids.length > 0,
  );
}

function isRegional(inv: RenderInvalidationView): boolean {
  return (
    inv.timeline_start != null &&
    inv.timeline_end != null &&
    Number.isFinite(inv.timeline_start) &&
    Number.isFinite(inv.timeline_end)
  );
}

function freshBreakdown(): StaleRenderBreakdown {
  return {
    stale: false,
    staleTrackIds: [],
    premixMissing: false,
    premixStaleVsStems: false,
    premixStaleVsMix: false,
    premixBehind: false,
    renderBehind: false,
    reconcileStale: false,
    reconcilePending: false,
    invalidations: [],
    wholeTrackIds: [],
    regionalOnlyTrackIds: [],
    allStaleAreWholeTrack: false,
    summary: MIX_FRESH_LABEL,
    detail: null,
  };
}

/** Derive what is out of date from project view + track stem_is_fresh. */
export function staleRenderBreakdown(
  project: ProjectView | null | undefined,
): StaleRenderBreakdown {
  if (!project) {
    return freshBreakdown();
  }
  // Tracks without source media have no audio to render. Adding an empty
  // track can write an invalidation, but it must not make a fresh project stale.
  const neverRendered =
    !projectHasSourceAudio(project) &&
    project.render_status.premix.exists !== true;
  if (neverRendered) {
    return freshBreakdown();
  }
  const rs = project.render_status;
  const tracksRs = (
    rs as {
      tracks?: Record<
        string,
        { stem_is_fresh?: boolean | null; stem_exists?: boolean }
      >;
    }
  ).tracks;
  const premix = rs.premix as {
    exists?: boolean;
    stale_vs_stems?: boolean;
    stale_vs_mix?: boolean;
  };

  const staleTrackIds: string[] = [];
  for (const t of project.tracks) {
    const info = tracksRs?.[t.id];
    const fresh = t.stem_is_fresh ?? (info ? info.stem_is_fresh : null);
    const exists = info?.stem_exists;
    if (fresh === false || exists === false) {
      staleTrackIds.push(t.id);
    }
  }

  const invalidations = readInvalidations(project);
  const wholeTrackIds = new Set<string>();
  const regionalTrackIds = new Set<string>();
  for (const inv of invalidations) {
    if (isRegional(inv)) {
      for (const tid of inv.track_ids) {
        regionalTrackIds.add(tid);
      }
    } else {
      for (const tid of inv.track_ids) {
        wholeTrackIds.add(tid);
      }
    }
  }

  const regionalOnlyTrackIds = [...regionalTrackIds].filter(
    (tid) => !wholeTrackIds.has(tid),
  );

  const premixMissing = premix?.exists === false;
  const premixStaleVsStems = premix?.stale_vs_stems === true;
  const premixStaleVsMix = premix?.stale_vs_mix === true;
  const premixBehind = premixMissing || premixStaleVsStems || premixStaleVsMix;
  const reconcilePending = rs.reconciliation?.pending === true;
  const reconcileStale =
    Boolean(rs.reconciliation?.stale) &&
    rs.reconciliation?.auto !== false &&
    !reconcilePending;
  // Freshness flags (needs_rerender / stem hashes / premix) are authoritative.
  // Invalidations are diagnostic only — do not mark stale from the journal alone.
  const renderBehind =
    Boolean(rs.needs_rerender) || staleTrackIds.length > 0 || premixBehind;

  const allStaleAreWholeTrack =
    staleTrackIds.length > 0 &&
    staleTrackIds.every(
      (tid) => wholeTrackIds.has(tid) || !regionalTrackIds.has(tid),
    ) &&
    regionalOnlyTrackIds.length === 0;

  const parts: string[] = [];
  if (renderBehind && invalidations.length) {
    const reasons = [...new Set(invalidations.map((i) => i.reason))];
    const regionalCount = invalidations.filter(isRegional).length;
    if (regionalCount) {
      parts.push(`${regionalCount} ${plural(regionalCount, "region")}`);
    }
    const wholeReasons = reasons.filter((r) =>
      invalidations.some((i) => i.reason === r && !isRegional(i)),
    );
    if (wholeReasons.length) {
      parts.push(wholeReasons.map(reasonChipLabel).join(", "));
    }
  } else if (renderBehind && staleTrackIds.length) {
    parts.push(`Stale stems: ${staleTrackIds.join(", ")}`);
  }
  if (premixMissing) {
    parts.push(MIX_MISSING_LABEL);
  } else if (premixStaleVsStems) {
    parts.push("Mix preview behind stems");
  }
  if (!premixMissing && premixStaleVsMix) {
    parts.push("Volume or mute changed");
  }
  if (reconcileStale) {
    parts.push("Transcript out of date");
  }

  const detail = parts.filter((p) => p !== MIX_MISSING_LABEL).join(" · ");

  return {
    stale: renderBehind,
    staleTrackIds,
    premixMissing,
    premixStaleVsStems,
    premixStaleVsMix,
    premixBehind,
    renderBehind,
    reconcileStale,
    reconcilePending,
    invalidations,
    wholeTrackIds: [...wholeTrackIds],
    regionalOnlyTrackIds,
    allStaleAreWholeTrack,
    summary: renderBehind
      ? parts.length
        ? parts.join(" · ")
        : MIX_STALE_LABEL
      : MIX_FRESH_LABEL,
    detail: detail || null,
  };
}

/**
 * Names one stale state of the mix, or null when a rebuild has nothing to do.
 * A new edit changes the key (its invalidation id, the stale stems, the premix
 * flags), so the auto-rebuild can tell a new change from a state it already
 * tried and could not clear.
 */
export function mixRebuildKey(breakdown: StaleRenderBreakdown): string | null {
  if (!breakdown.renderBehind) {
    return null;
  }
  return JSON.stringify([
    [...breakdown.staleTrackIds].sort(),
    breakdown.premixMissing,
    breakdown.premixStaleVsStems,
    breakdown.premixStaleVsMix,
    breakdown.invalidations.map((inv) => inv.id).sort(),
  ]);
}

export function invalidationsForTrack(
  breakdown: StaleRenderBreakdown,
  trackId: string,
): RenderInvalidationView[] {
  return breakdown.invalidations.filter((inv) =>
    inv.track_ids.includes(trackId),
  );
}

export function wholeTrackReasonsForTrack(
  breakdown: StaleRenderBreakdown,
  trackId: string,
): string[] {
  const reasons = new Set<string>();
  for (const inv of invalidationsForTrack(breakdown, trackId)) {
    if (!isRegional(inv)) {
      reasons.add(inv.reason);
    }
  }
  if (
    reasons.size === 0 &&
    breakdown.staleTrackIds.includes(trackId) &&
    breakdown.invalidations.length === 0
  ) {
    reasons.add("other");
  }
  return [...reasons];
}
