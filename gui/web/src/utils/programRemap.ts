import { TIME_EPS_SEC as EPS } from "../types/limits.generated";

export interface ProgramShot {
  id: string;
  start: number;
  end: number;
  cam: string;
  source: "auto" | "pinned";
  reviewed: boolean;
}

export interface ProgramOverlay {
  id: string;
  kind: "broll" | "still" | "lower_third";
  start: number;
  end: number;
  ref: string;
}

export interface ProgramView {
  shots: ProgramShot[];
  overlays: ProgramOverlay[];
}

export interface ProgramRemap {
  program: ProgramView;
  droppedShots: string[];
  droppedOverlays: string[];
}

type Place = { start: number; end: number | null } | null;
type Timed = { id: string; start: number; end: number };

function remapIntervalForCut(
  start: number,
  end: number,
  cutStart: number,
  cutEnd: number,
): Place {
  if (cutEnd <= cutStart) return { start, end };
  const delta = cutEnd - cutStart;
  if (end <= cutStart + EPS) return { start, end };
  if (start >= cutEnd - EPS) return { start: start - delta, end: end - delta };
  if (start >= cutStart - EPS && end <= cutEnd + EPS) return null;
  const newStart = start < cutStart ? start : cutStart;
  const newEnd = end <= cutEnd ? cutStart : end - delta;
  if (newEnd <= newStart + EPS) return null;
  return { start: newStart, end: newEnd };
}

function afterClose(value: number, at: number, duration: number): number {
  const cutStart = at + duration;
  if (value <= cutStart + EPS) return value;
  if (value >= at - EPS) return value + duration;
  return cutStart;
}

function startAfterInsert(start: number, at: number, duration: number): number {
  if (duration < 0) return afterClose(start, at, duration);
  return start >= at - EPS ? start + duration : start;
}

function endAfterInsert(
  start: number,
  end: number,
  at: number,
  duration: number,
): number {
  if (duration < 0) return afterClose(end, at, duration);
  const moved = start >= at - EPS || end > at + EPS;
  return moved ? end + duration : end;
}

function remapIntervalForReplace(
  start: number,
  end: number,
  from: number,
  to: number,
  length: number,
): { start: number; end: number | null } {
  const delta = length - (to - from);
  if (end <= start) {
    if (start <= from + EPS) return { start, end };
    if (start >= to - EPS) return { start: start + delta, end };
    return { start: from, end };
  }
  if (end <= from + EPS) return { start, end };
  if (start >= to - EPS) return { start: start + delta, end: end + delta };
  if (start < from - EPS) {
    return { start, end: end >= to - EPS ? end + delta : from };
  }
  if (end >= to - EPS) {
    if (start <= from + EPS) return { start: from, end: end + delta };
    if (end <= to + EPS) return { start: from, end: from + length };
    return { start: from + length, end: end + delta };
  }
  return { start: from, end: null };
}

function place<T extends Timed>(
  items: T[],
  where: (item: T) => Place,
): { kept: T[]; dropped: string[] } {
  const kept: T[] = [];
  const dropped: string[] = [];
  for (const item of items) {
    const at = where(item);
    if (at === null || at.end === null || at.end <= at.start + EPS) {
      dropped.push(item.id);
    } else {
      kept.push({ ...item, start: at.start, end: at.end });
    }
  }
  return { kept, dropped };
}

function rebuilt(
  shots: { kept: ProgramShot[]; dropped: string[] },
  overlays: { kept: ProgramOverlay[]; dropped: string[] },
): ProgramRemap {
  return {
    program: { shots: shots.kept, overlays: overlays.kept },
    droppedShots: shots.dropped,
    droppedOverlays: overlays.dropped,
  };
}

export function remapProgramForCut(
  program: ProgramView,
  cutStart: number,
  cutEnd: number,
): ProgramRemap {
  const where = (item: Timed): Place =>
    remapIntervalForCut(item.start, item.end, cutStart, cutEnd);
  return rebuilt(place(program.shots, where), place(program.overlays, where));
}

export function shiftProgramForInsert(
  program: ProgramView,
  at: number,
  duration: number,
): ProgramRemap {
  const where = (item: Timed): Place => ({
    start: startAfterInsert(item.start, at, duration),
    end: endAfterInsert(item.start, item.end, at, duration),
  });
  const shots = place(program.shots, (shot) => {
    const moved = where(shot);
    const abuts =
      Math.abs(shot.end - at) <= EPS &&
      program.shots.some((other) => Math.abs(other.start - at) <= EPS);
    return moved && duration > 0 && abuts
      ? { start: moved.start, end: shot.end + duration }
      : moved;
  });
  return rebuilt(shots, place(program.overlays, where));
}

export function remapProgramForReplace(
  program: ProgramView,
  from: number,
  to: number,
  length: number,
): ProgramRemap {
  const where = (item: Timed): Place =>
    remapIntervalForReplace(item.start, item.end, from, to, length);
  return rebuilt(place(program.shots, where), place(program.overlays, where));
}
