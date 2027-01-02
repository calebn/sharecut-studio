import type { ConsentWindow, PauseEntry } from "../types";

export type Timing = {
  take_index: number;
  session_start_wall_ms?: number;
  stopped_wall_ms?: number | null;
  pauses?: PauseEntry[];
  consent_windows?: Record<string, ConsentWindow[]>;
  consented_participant_ids?: string[];
  consent_lead_ms?: number | null;
  declined_spans?: { start_ms: number; duration_ms: number }[];
  discarded?: boolean;
};
type Span = { from: number; until: number };
function check(valid: boolean) {
  if (!valid)
    throw new Error(
      "The recording needs valid participation and timing information.",
    );
}

function windows(take: Timing, participant: string) {
  if (take.discarded) return [];
  if (take.consent_windows !== undefined) {
    const entries = take.consent_windows[participant];
    if (!Array.isArray(entries)) return [];
    let last = 0;
    return entries.map(({ start_wall_ms: from, end_wall_ms: end }) => {
      const until = end ?? Infinity;
      check(
        Number.isSafeInteger(from) &&
          from >= last &&
          (end == null || Number.isSafeInteger(end)) &&
          until >= from,
      );
      last = until;
      return { from, until };
    });
  }
  const roster = take.consented_participant_ids;
  if (
    roster !== undefined &&
    (!Array.isArray(roster) || !roster.includes(participant))
  )
    return [];
  if (!roster && !("consent_lead_ms" in take)) return [];
  return [{ from: 0, until: Infinity }];
}

export function permitsWhole(
  take: Timing,
  participant: string,
  from: number,
  until: number,
) {
  try {
    return windows(take, participant).some(
      (span) => span.from <= from && span.until >= until,
    );
  } catch {
    return false;
  }
}

// Live and removed-guest grants carry wall times. Recovery grants describe
// participation on the recording clock, which does not advance during pauses.
export function permittedIntervals(
  take: Timing,
  participant: string,
  start: number,
  stop: number,
  pauses: PauseEntry[],
) {
  const allowed = windows(take, participant);
  const result: Span[] = [];
  let lead = 0;
  if ("consent_lead_ms" in take || "declined_spans" in take) {
    lead = take.consent_lead_ms ?? Number.NaN;
    check(
      Number.isSafeInteger(lead) &&
        lead >= 0 &&
        Array.isArray(take.declined_spans),
    );
  }
  const active: Span[] = [];
  for (const { start_ms, duration_ms } of take.declined_spans ?? []) {
    const end = start_ms + duration_ms;
    check(
      Number.isSafeInteger(start_ms) &&
        start_ms >= lead &&
        Number.isSafeInteger(duration_ms) &&
        duration_ms > 0 &&
        Number.isSafeInteger(end),
    );
    active.push({ from: lead, until: start_ms });
    lead = end;
  }
  active.push({ from: lead, until: Infinity });
  let from = start,
    elapsed = 0;
  for (const pause of [
    ...pauses,
    { pause_wall_ms: stop, resume_wall_ms: stop },
  ]) {
    const until = pause.pause_wall_ms,
      resume = pause.resume_wall_ms ?? stop;
    check(
      Number.isSafeInteger(until) &&
        Number.isSafeInteger(resume) &&
        until >= from &&
        resume >= until &&
        resume <= stop,
    );
    for (const w of allowed)
      for (const a of active) {
        const left = Math.max(from, w.from, from + a.from - elapsed);
        const right = Math.min(until, w.until, from + a.until - elapsed);
        if (right > left) result.push({ from: left, until: right });
      }
    elapsed += until - from;
    from = resume;
  }
  return result;
}
