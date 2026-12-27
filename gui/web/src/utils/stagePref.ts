/**
 * Per-browser stage conveniences: the stage last used and the Deliver output
 * open in each project, the missing camera video dismissed there, and the Script
 * pane state. Not project state (see
 * `docs/persistence.md`).
 */
import { isShareProjectKey } from "../shareMode";
import {
  OUTPUT_IDS,
  type OutputId,
  STAGE_IDS,
  type StageId,
} from "../types/stage";
import { readLocal, removeLocal, writeLocal } from "./storage";

const LAST_STAGE_PREFIX = "sharecut.lastStage:";
const DELIVER_OUTPUT_PREFIX = "sharecut.deliverOutput:";
const VIDEO_LOSS_PREFIX = "sharecut.videoLossSeen:";
const STAGE_PREF_PREFIXES = [
  LAST_STAGE_PREFIX,
  DELIVER_OUTPUT_PREFIX,
  VIDEO_LOSS_PREFIX,
] as const;
const SCRIPT_COLLAPSED_STORAGE_KEY = "sharecut.scriptCollapsed";
const SCRIPT_FOCUS_STORAGE_KEY = "sharecut.scriptFocus";

function keyed(prefix: string, projectPath: string): string | null {
  return projectPath && !isShareProjectKey(projectPath)
    ? prefix + projectPath
    : null;
}

function readKeyed<T extends string>(
  prefix: string,
  projectPath: string,
  ids: readonly T[],
): T | null {
  const key = keyed(prefix, projectPath);
  const raw = key ? readLocal(key) : null;
  return ids.find((id) => id === raw) ?? null;
}

function writeKeyed(prefix: string, projectPath: string, value: string) {
  const key = keyed(prefix, projectPath);
  if (key) writeLocal(key, value);
}

export const readLastStage = (projectPath: string): StageId | null =>
  readKeyed(LAST_STAGE_PREFIX, projectPath, STAGE_IDS);

export const writeLastStage = (projectPath: string, stage: StageId) =>
  writeKeyed(LAST_STAGE_PREFIX, projectPath, stage);

export const readDeliverOutput = (projectPath: string): OutputId | null =>
  readKeyed(DELIVER_OUTPUT_PREFIX, projectPath, OUTPUT_IDS);

export const writeDeliverOutput = (projectPath: string, id: OutputId) =>
  writeKeyed(DELIVER_OUTPUT_PREFIX, projectPath, id);

/** Values storage refused, held for this tab. */
const unsaved = new Map<string, string>();

/** The missing camera video dismissed in a project: seconds by session and cause. */
export function readVideoLossSeen(
  projectPath: string,
): Record<string, Record<string, number>> {
  const key = keyed(VIDEO_LOSS_PREFIX, projectPath);
  const raw = key ? (unsaved.get(key) ?? readLocal(key)) : null;
  try {
    const value: unknown = JSON.parse(raw ?? "{}");
    return isAmounts(value) ? value : {};
  } catch {
    return {};
  }
}

function isAmounts(
  value: unknown,
): value is Record<string, Record<string, number>> {
  const record = (v: unknown): v is object =>
    typeof v === "object" && v !== null && !Array.isArray(v);
  return (
    record(value) &&
    Object.values(value).every(
      (amounts) =>
        record(amounts) &&
        Object.values(amounts).every((sec) => typeof sec === "number"),
    )
  );
}

export function writeVideoLossSeen(
  projectPath: string,
  seen: Record<string, Record<string, number>>,
): void {
  const key = keyed(VIDEO_LOSS_PREFIX, projectPath);
  if (!key) return;
  const value = JSON.stringify(seen);
  if (writeLocal(key, value)) unsaved.delete(key);
  else unsaved.set(key, value);
}

/**
 * Copy remembered stage prefs when an episode moves to a new path, leaving
 * any preference already saved at the destination intact.
 */
export function carryStagePrefs(fromPath: string, toPath: string): void {
  for (const prefix of STAGE_PREF_PREFIXES) {
    const fromKey = keyed(prefix, fromPath);
    const toKey = keyed(prefix, toPath);
    if (!fromKey || !toKey || fromKey === toKey) continue;
    const saved = readLocal(fromKey);
    if (saved === null || readLocal(toKey) !== null) continue;
    writeLocal(toKey, saved);
  }
}

/** Forget remembered stage prefs when an episode leaves the recent list. */
export function removeStagePrefs(projectPath: string): void {
  for (const prefix of STAGE_PREF_PREFIXES) {
    const key = keyed(prefix, projectPath);
    if (key) {
      unsaved.delete(key);
      removeLocal(key);
    }
  }
}

function readFlag(key: string): boolean {
  return readLocal(key) === "1";
}

function writeFlag(key: string, on: boolean): void {
  if (on) writeLocal(key, "1");
  else removeLocal(key);
}

export const readScriptCollapsed = () => readFlag(SCRIPT_COLLAPSED_STORAGE_KEY);
export const writeScriptCollapsed = (on: boolean) =>
  writeFlag(SCRIPT_COLLAPSED_STORAGE_KEY, on);
export const readScriptFocus = () => readFlag(SCRIPT_FOCUS_STORAGE_KEY);
export const writeScriptFocus = (on: boolean) =>
  writeFlag(SCRIPT_FOCUS_STORAGE_KEY, on);

const SCRIPT_WIDTH_STORAGE_KEY = "sharecut.scriptWidth";

/** The Script pane's width in rem, or null before the person has dragged it. */
export function readScriptWidth(): number | null {
  const n = Number(readLocal(SCRIPT_WIDTH_STORAGE_KEY));
  return Number.isFinite(n) && n > 0 ? n : null;
}

export function writeScriptWidth(rem: number | null): void {
  if (rem == null) removeLocal(SCRIPT_WIDTH_STORAGE_KEY);
  else writeLocal(SCRIPT_WIDTH_STORAGE_KEY, rem.toFixed(2));
}
