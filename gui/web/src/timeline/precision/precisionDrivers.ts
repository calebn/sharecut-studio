import { keptLine } from "../../comments/keptLine";
import {
  endPreview,
  showPreview,
  supersedePreview,
} from "../../document/applyDocumentUpdate";
import { currentDocumentSeq } from "../../document/cursor";
import {
  NUDGE_KINDS,
  type NudgeField,
  nudgeAxis,
  nudgeKey,
  previewsAsDraft,
  sameNudgeBase,
  saveNudge,
  withNudge,
  withNudgeIfUnchanged,
  withNudgeReverted,
} from "../../edit/nudge";
import { useDawStore } from "../../state/dawStore";
import type { ProjectView } from "../../types/project";
import { errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";

export interface PrecisionDriver {
  /** Starts a draft at the saved value; false when it cannot edit now. */
  begin(): boolean;
  /** Previews `value` (field units). */
  show(value: number): void;
  /** Saves the last value shown, as one undoable edit. */
  commit(): Promise<void>;
  /** Drops the draft, saving nothing. */
  cancel(): void;
}

const registered = new Map<string, PrecisionDriver>();
const fallbacks = new Set<
  (kind: string, id: string) => PrecisionDriver | null
>();

export function driverKey(kind: string, id: string): string {
  return `${kind}:${id}`;
}

export function registerPrecisionDriver(
  key: string,
  driver: PrecisionDriver,
): () => void {
  registered.set(key, driver);
  return () => {
    if (registered.get(key) === driver) registered.delete(key);
  };
}

/** Register a lazy lane-level resolver for clip handles without per-clip map entries. */
export function registerPrecisionFallback(
  resolver: (kind: string, id: string) => PrecisionDriver | null,
): () => void {
  fallbacks.add(resolver);
  return () => {
    fallbacks.delete(resolver);
  };
}

export function nudgeDriver(field: NudgeField, name: string): PrecisionDriver {
  let token: symbol | null = null;
  let origin: ProjectView | null = null;
  let path = "";
  let seq = 0;
  let preview: ProjectView | null = null;
  let value = Number.NaN;
  const key = nudgeKey(field);
  const end = () => {
    const ended = { from: origin, shown: preview, owner: token };
    origin = null;
    preview = null;
    token = null;
    return ended;
  };
  const revert = (from: ProjectView | null, owner: symbol | null) => {
    if (!owner) return;
    const shown = useDawStore.getState().project;
    if (
      from &&
      currentDocumentSeq() <= seq &&
      shown &&
      nudgeAxis(shown, field)?.value === value
    )
      endPreview(key, owner, (p) => withNudgeReverted(p, from, field));
    else supersedePreview(key, owner);
  };
  return {
    begin() {
      const s = useDawStore.getState();
      if (!previewsAsDraft(field) || !s.project) return false;
      origin = s.project;
      path = s.projectPath;
      seq = currentDocumentSeq();
      preview = null;
      token = Symbol(key);
      value = nudgeAxis(origin, field)?.value ?? Number.NaN;
      return Number.isFinite(value);
    },
    show(next) {
      if (!origin) return;
      const shown = withNudge(origin, field, next);
      if (!token) return;
      const from = origin;
      try {
        showPreview(
          key,
          token,
          (p) => withNudgeIfUnchanged(p, from, field, next),
          (p) => withNudge(p, field, next),
          (p) => sameNudgeBase(p, from, field),
        );
      } catch {
        // Too many pending drafts: this frame is not shown, so it is not the value to save.
        return;
      }
      value = next;
      preview = shown;
    },
    async commit() {
      const { from, shown, owner } = end();
      if (!from || !shown) {
        revert(from, owner);
        return;
      }
      const store = useDawStore.getState();
      try {
        const saved = await saveNudge(
          path,
          from,
          field,
          value,
          () => true,
          () => undefined,
        );
        if (saved) {
          // A queued save keeps the value shown through its own command draft.
          if (owner) endPreview(key, owner);
          const keptNoun =
            field.kind === "fade"
              ? "Fade"
              : field.kind === "pending"
                ? "Pending edit timing"
                : null;
          store.announceStatus(
            saved.queued && keptNoun
              ? keptLine(keptNoun, null)
              : NUDGE_KINDS[field.kind].saved,
            { undo: saved.undo },
          );
        } else {
          revert(from, owner);
        }
      } catch (error) {
        revert(from, owner);
        // A refusal for a project that is no longer open is not news in this one.
        if (useDawStore.getState().projectPath === path)
          store.announceStatus(
            toastCopy("timeline.targetNotSaved", name, errorMessage(error)),
            { tone: "error" },
          );
      }
    },
    cancel() {
      const { from, owner } = end();
      revert(from, owner);
    },
  };
}

export function precisionDriver(
  kind: string,
  id: string,
  field: NudgeField,
  name: string,
): PrecisionDriver | null {
  if (field.kind === "fade" || field.kind === "trim") {
    const direct = registered.get(driverKey(kind, id));
    if (direct) return direct;
    for (const resolver of fallbacks) {
      const resolved = resolver(kind, id);
      if (resolved) return resolved;
    }
    return null;
  }
  return nudgeDriver(field, name);
}
