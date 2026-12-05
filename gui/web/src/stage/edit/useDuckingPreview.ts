import { useState, useSyncExternalStore } from "react";
import { type DuckingPlan, previewDucking } from "../../api";
import {
  type DuckingKind,
  type DuckingRefusal,
  duckingKind,
  duckingRefusal,
  duckingRefusedMessage,
} from "../../commands/duckingCopy";
import { useTriggerEffect } from "../../hooks/useTriggerEffect";
import {
  duckingReplanCount,
  subscribeDuckingReplan,
} from "../../state/duckingReplan";
import { useDaw } from "../../state/useDaw";

/** What the dry run says about the music tracks right now. */
export type DuckingPreview =
  | { kind: "checking" }
  | { kind: "unreachable" }
  | { kind: "refused"; message: string }
  | { kind: DuckingRefusal }
  | { kind: DuckingKind; plan: DuckingPlan };

/** Long enough that a burst of edits plans once, short enough to feel live. */
export const DUCKING_PREVIEW_DEBOUNCE_MS = 500;

interface PreviewKey {
  enabled: boolean;
  projectPath: string;
  headId: string | null;
  replan: number;
}

interface PreviewState {
  key: PreviewKey;
  preview: DuckingPreview;
}

function sameKey(a: PreviewKey, b: PreviewKey): boolean {
  return (
    a.enabled === b.enabled &&
    a.projectPath === b.projectPath &&
    a.headId === b.headId &&
    a.replan === b.replan
  );
}

/**
 * Dry-runs ducking while `enabled`, again whenever the episode's history moves
 * (a cut or move leaves old dips behind, so the plan then differs), whenever an
 * apply was refused (the plan can move without the head, for example when the
 * pipeline settings change), and on every open. Nothing is stored: the dry run
 * is the stale signal. A superseded dry run is aborted.
 */
export function useDuckingPreview(enabled: boolean): DuckingPreview {
  const projectPath = useDaw((s) => s.projectPath);
  const headId = useDaw((s) => s.project?.history.head_id ?? null);
  const replan = useSyncExternalStore(
    subscribeDuckingReplan,
    duckingReplanCount,
  );
  const currentKey: PreviewKey = { enabled, projectPath, headId, replan };
  const [state, setState] = useState<PreviewState>(() => ({
    key: currentKey,
    preview: { kind: "checking" },
  }));
  const keyChanged = !sameKey(state.key, currentKey);
  if (keyChanged || (!enabled && state.preview.kind !== "checking")) {
    setState({ key: currentKey, preview: { kind: "checking" } });
  }

  useTriggerEffect(() => {
    if (!enabled) return;
    let live = true;
    const controller = new AbortController();
    const effectKey: PreviewKey = { enabled, projectPath, headId, replan };
    const timer = setTimeout(() => {
      previewDucking(projectPath, controller.signal).then(
        (plan) => {
          if (!live) return;
          const next: DuckingPreview = { kind: duckingKind(plan), plan };
          setState((cur) =>
            sameKey(cur.key, effectKey) ? { ...cur, preview: next } : cur,
          );
        },
        (error: unknown) => {
          if (!live) return;
          const refusal = duckingRefusal(error);
          const message = duckingRefusedMessage(error);
          const next: DuckingPreview = refusal
            ? { kind: refusal }
            : message !== null
              ? { kind: "refused", message }
              : { kind: "unreachable" };
          setState((cur) =>
            sameKey(cur.key, effectKey) ? { ...cur, preview: next } : cur,
          );
        },
      );
    }, DUCKING_PREVIEW_DEBOUNCE_MS);
    return () => {
      live = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [enabled, projectPath, headId, replan]);

  return !enabled || keyChanged ? { kind: "checking" } : state.preview;
}
