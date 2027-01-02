import type { AutomationEnvelope, AutomationPoint } from "../types/project";
import { linearToDb } from "./audio";
import { upperBound } from "./math";

export const ENVELOPE_VALUE_MAX = 1.5;

export function clampEnvelopeValue(value: number): number {
  return Math.max(0, Math.min(ENVELOPE_VALUE_MAX, value));
}

/** Same sentence the server refuses with, so the editor and every other caller read alike. */
export function envelopeTimeRangeMessage(timelineEnd: number): string {
  const end = Math.floor(Math.max(timelineEnd, 0) * 1000) / 1000;
  return `Time must be from 0 to ${end} seconds, the end of the timeline.`;
}

export function findVolumeEnvelope(
  envelopes: readonly AutomationEnvelope[] | undefined,
  trackId: string,
): AutomationEnvelope | undefined {
  return envelopes?.find(
    (e) => e.track_id === trackId && e.parameter === "volume",
  );
}

/** A point that keeps the settings of a ducking run in its id: it lies on the first point and plays nothing. */
const SETTINGS_POINT = /^(mix:)?duck:g:[0-9a-f]+(:\d+){6}$/;

/** The points of a track's volume line that play, in order. */
export function sortedVolumePoints(
  envelopes: readonly AutomationEnvelope[] | undefined,
  trackId: string,
): AutomationPoint[] {
  const env = findVolumeEnvelope(envelopes, trackId);
  if (!env) {
    return [];
  }
  return env.points
    .filter((point) => !SETTINGS_POINT.test(point.id))
    .sort((a, b) => a.time - b.time);
}

/** Positions closer than this are the same point (drag jitter, float noise). */
export const ENVELOPE_POINT_EPSILON = 1e-6;

/** Same identity and position; the one "point unchanged" rule for drag and inspector. */
export function sameEnvelopePoint(
  a: AutomationPoint,
  b: AutomationPoint,
): boolean {
  return (
    a.id === b.id &&
    Math.abs(a.time - b.time) <= ENVELOPE_POINT_EPSILON &&
    Math.abs(a.value - b.value) <= ENVELOPE_POINT_EPSILON
  );
}

/** Replace a track's volume points, leaving other parameters (e.g. pan) alone. */
export function withVolumeEnvelopePoints(
  envelopes: AutomationEnvelope[],
  trackId: string,
  points: AutomationPoint[],
): AutomationEnvelope[] {
  const current = findVolumeEnvelope(envelopes, trackId);
  if (!current) {
    return [...envelopes, { track_id: trackId, parameter: "volume", points }];
  }
  return envelopes.map((e) => (e === current ? { ...e, points } : e));
}

export function addVolumePoint(
  existing: readonly AutomationPoint[],
  point: AutomationPoint,
  timelineEnd: number,
  endpointIds: Readonly<{ start: string; end: string }>,
): AutomationPoint[] {
  if (existing.length > 0) {
    return [...existing, point].sort((a, b) => a.time - b.time);
  }
  if (timelineEnd === 0) return [{ ...point, time: 0 }];

  const priorLevel = envelopeValueAt(existing, point.time);

  const startDistance = Math.abs(point.time);
  const endDistance = Math.abs(timelineEnd - point.time);
  if (startDistance <= ENVELOPE_POINT_EPSILON && startDistance <= endDistance) {
    return [
      { ...point, time: 0 },
      { id: endpointIds.end, time: timelineEnd, value: priorLevel },
    ];
  }
  if (endDistance <= ENVELOPE_POINT_EPSILON) {
    return [
      { id: endpointIds.start, time: 0, value: priorLevel },
      { ...point, time: timelineEnd },
    ];
  }
  return [
    { id: endpointIds.start, time: 0, value: priorLevel },
    point,
    { id: endpointIds.end, time: timelineEnd, value: priorLevel },
  ].sort((a, b) => a.time - b.time);
}

export function replaceEnvelopePoint(
  points: readonly AutomationPoint[],
  next: AutomationPoint,
): AutomationPoint[] {
  return points
    .map((point) => (point.id === next.id ? next : point))
    .sort((a, b) => a.time - b.time);
}

interface PreparedEnvelope {
  readonly times: readonly number[];
  readonly values: readonly number[];
  readonly hasNaN: boolean;
}

const preparedEnvelopeCache = new WeakMap<
  readonly AutomationPoint[],
  PreparedEnvelope
>();

function prepareEnvelope(points: readonly AutomationPoint[]): PreparedEnvelope {
  const cached = preparedEnvelopeCache.get(points);
  if (cached) return cached;
  let sorted = true;
  let hasNaN = false;
  let prev = -Infinity;
  for (let i = 0; i < points.length; i++) {
    const t = points[i]!.time;
    if (Number.isNaN(t)) {
      hasNaN = true;
    } else if (i > 0 && t < prev) {
      sorted = false;
    }
    prev = t;
  }
  const ordered =
    sorted && !hasNaN ? points : [...points].sort((a, b) => a.time - b.time);
  const times: number[] = new Array(ordered.length);
  const values: number[] = new Array(ordered.length);
  for (let i = 0; i < ordered.length; i++) {
    const p = ordered[i]!;
    times[i] = p.time;
    values[i] = p.value;
  }
  const prepared: PreparedEnvelope = { times, values, hasNaN };
  preparedEnvelopeCache.set(points, prepared);
  return prepared;
}

export function envelopeValueAt(
  points: readonly AutomationPoint[],
  time: number,
): number {
  if (points.length === 0) return 1;
  const prepared = prepareEnvelope(points);
  if (prepared.hasNaN || Number.isNaN(time)) {
    const sorted = [...points].sort((a, b) => a.time - b.time);
    if (time < sorted[0]!.time) return sorted[0]!.value;
    for (let i = 1; i < sorted.length; i++) {
      const next = sorted[i]!;
      if (time < next.time) {
        const previous = sorted[i - 1]!;
        return (
          previous.value +
          ((next.value - previous.value) * (time - previous.time)) /
            (next.time - previous.time)
        );
      }
    }
    return sorted[sorted.length - 1]!.value;
  }
  const { times, values } = prepared;
  if (time < times[0]!) return values[0]!;
  if (time >= times[times.length - 1]!) return values[values.length - 1]!;
  const idx = upperBound(times, time);
  const prevT = times[idx - 1]!;
  const prevV = values[idx - 1]!;
  const nextT = times[idx]!;
  const nextV = values[idx]!;
  return prevV + ((nextV - prevV) * (time - prevT)) / (nextT - prevT);
}

export function sameEnvelopePoints(
  a: readonly AutomationPoint[],
  b: readonly AutomationPoint[],
): boolean {
  return (
    a.length === b.length &&
    a.every((point, index) => {
      const other = b[index];
      return (
        other != null &&
        point.id === other.id &&
        point.time === other.time &&
        point.value === other.value
      );
    })
  );
}

/**
 * The volume envelope's gain in dB at a timeline time, or null when the track
 * has no volume envelope points (the mix then applies no envelope at all).
 */
export function volumeEnvelopeDbAt(
  envelopes: readonly AutomationEnvelope[] | undefined,
  trackId: string,
  timeSec: number,
): number | null {
  const points = findVolumeEnvelope(envelopes, trackId)?.points;
  if (!points || points.length === 0) {
    return null;
  }
  return linearToDb(envelopeValueAt(points, timeSec));
}
