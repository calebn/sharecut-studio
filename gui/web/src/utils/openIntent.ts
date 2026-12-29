/**
 * What Home asked of the project it is about to open: the stage a card named,
 * and whether to start processing the audio Home just imported. Edit's empty
 * Script also writes `autoRun` when it hands the episode to Prepare. `notes` has the
 * videos that Home could not import as audio, to say where they go, and which files were cut off. One-shot and
 * per tab (`sessionStorage`), keyed by project path: the studio takes each part
 * once after the project loads, so a reload or a later open never replays it.
 * Not project state (see `docs/persistence.md`).
 */
import { STAGE_IDS, type StageId } from "../types/stage";
import { getTab, removeTab, setTab } from "./tabStorage";

const PREFIX = "sharecut.openIntent:";

export type ImportNotes = {
  names: string[];
  /** This computer takes cameras, so they have a place to go. */
  cameras: boolean;
  /** What to say of the files that came in. */
  fileNotes?: string;
};

export type OpenIntent = {
  stage?: StageId;
  autoRun?: boolean;
  autoRoom?: boolean;
  notes?: ImportNotes;
};

function notesOf(value: unknown): ImportNotes | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { names, cameras, fileNotes } = value as Record<string, unknown>;
  if (!Array.isArray(names)) return undefined;
  const notes = { names: names.map(String), cameras: cameras === true };
  if (typeof fileNotes === "string") return { ...notes, fileNotes };
  return names.length > 0 ? notes : undefined;
}

function read(projectPath: string): OpenIntent {
  try {
    const raw = getTab(PREFIX + projectPath);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object") return {};
    const { stage, autoRun, autoRoom, notes } = parsed as Record<
      string,
      unknown
    >;
    return {
      stage: STAGE_IDS.find((id) => id === stage),
      autoRun: autoRun === true ? true : undefined,
      autoRoom: autoRoom === true ? true : undefined,
      notes: notesOf(notes),
    };
  } catch {
    return {};
  }
}

function write(projectPath: string, intent: OpenIntent): void {
  const empty =
    intent.stage === undefined &&
    !intent.autoRun &&
    !intent.autoRoom &&
    !intent.notes;
  if (empty) removeTab(PREFIX + projectPath);
  else setTab(PREFIX + projectPath, JSON.stringify(intent));
}

export function writeOpenIntent(projectPath: string, intent: OpenIntent): void {
  if (projectPath) write(projectPath, intent);
}

/** Ask Prepare to start processing on arrival, keeping what else the intent holds. */
export function requestAutoRun(projectPath: string): void {
  if (projectPath) write(projectPath, { ...read(projectPath), autoRun: true });
}

/** The stage Home named, removed so it applies once. */
export function takeOpenStage(projectPath: string): StageId | null {
  const intent = read(projectPath);
  if (intent.stage === undefined) return null;
  write(projectPath, { ...intent, stage: undefined });
  return intent.stage;
}

/** True once when Home or Edit's empty Script wants this project's audio processed on arrival. */
export function takeAutoRun(projectPath: string): boolean {
  const intent = read(projectPath);
  if (!intent.autoRun) return false;
  write(projectPath, { ...intent, autoRun: undefined });
  return true;
}

/** True once when Home sent the host to Record to make its first room. */
export function takeAutoRoom(projectPath: string): boolean {
  const intent = read(projectPath);
  if (!intent.autoRoom) return false;
  write(projectPath, { ...intent, autoRoom: undefined });
  return true;
}

/** What to say of the import that Home opened this project with, once. */
export function takeImportNotes(projectPath: string): ImportNotes | null {
  const intent = read(projectPath);
  if (!intent.notes) return null;
  write(projectPath, { ...intent, notes: undefined });
  return intent.notes;
}

/** The stage Home named, left in place: the Loading cover draws that stage's layout. */
export function peekOpenStage(projectPath: string): StageId | null {
  return read(projectPath).stage ?? null;
}
