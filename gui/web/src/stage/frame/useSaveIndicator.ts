import { isTauri } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  downloadProjectFile,
  isHostProjectKey,
  revealProject,
} from "../../api";
import { useSavedCopyDate } from "../../state/savedCopy";
import { useDaw } from "../../state/useDaw";
import type { SaveIndicatorProps } from "../../system/SaveIndicator";
import { shareOrSave } from "../../utils/shareOrSave";
import type { SaveState } from "./saveState";
import { type SaveAttention, useSaveState } from "./useSaveState";

/** How long the check stays after a save finishes. */
const JUST_SAVED_MS = 2000;

type SaveIndicatorOptions = {
  download?: (signal: AbortSignal) => void | Promise<void>;
  savedAtMs?: number;
};

export function saveIndicatorOf(
  state: SaveState,
  attention: SaveAttention,
  justSaved = false,
  retriesInPlace = false,
  options: SaveIndicatorOptions = {},
): SaveIndicatorProps {
  const { download, savedAtMs } = options;
  const run = attention.kind === "button" ? attention.activate : undefined;
  const actionOf = (kind: "retry" | "attention") =>
    run ? { action: { kind, run } } : {};
  const downloadOf = () => (download ? { onDownload: download } : {});
  switch (state.kind) {
    case "saving":
      return { state: "saving", ...downloadOf() };
    case "saved":
      return {
        state: "saved",
        justSaved,
        ...(savedAtMs !== undefined ? { savedAtMs } : {}),
        ...downloadOf(),
      };
    case "waiting":
      return {
        state: state.guest ? "waiting" : "offline",
        waiting: state.count,
        ...(state.hold ? { hold: state.hold } : {}),
        ...(state.guest ? {} : downloadOf()),
      };
    case "unreachable":
      return { state: "unreachable", waiting: state.count };
    case "unkept":
      return { state: "unkept", storageCause: state.cause };
    case "away":
      return { state: "away", cause: state.cause, waiting: state.count };
    case "unknown": {
      const retries = retriesInPlace && state.recovery === "retry-same-command";
      return {
        state: "failed",
        failure: "unknown",
        ...(retries ? { kept: true } : {}),
        ...actionOf(retries ? "retry" : "attention"),
        ...downloadOf(),
      };
    }
    case "failed":
      return state.cause === "unreadable"
        ? {
            state: "failed",
            failure: "unreadable",
            ...actionOf("retry"),
            ...downloadOf(),
          }
        : {
            state: "failed",
            failure: "project-unavailable",
            reason: state.reason,
            ...actionOf("attention"),
          };
  }
}

/** Null when there is nothing to say: a queue not read yet. */
export function useSaveIndicator(): SaveIndicatorProps | null {
  const { state, attention, retriesInPlace } = useSaveState();
  const projectPath = useDaw((s) => s.projectPath);
  const isHost = !!projectPath && isHostProjectKey(projectPath);
  const download = useCallback(
    async (signal: AbortSignal) => {
      if (isTauri()) {
        await revealProject(projectPath);
        return;
      }
      const file = await downloadProjectFile(projectPath, signal);
      await shareOrSave({ ...file, type: "application/json" }, signal);
    },
    [projectPath],
  );
  const [savedAtMs, setSavedAtMs] = useState<number | undefined>(undefined);
  const savedAt = useSavedCopyDate();
  const [justSaved, setJustSaved] = useState(false);
  const previous = useRef<SaveState["kind"] | null>(null);
  const kind = state?.kind ?? null;
  useEffect(() => {
    setSavedAtMs(undefined);
    previous.current = null;
  }, [projectPath]);
  useEffect(() => {
    const before = previous.current;
    previous.current = kind;
    if (kind !== "saved") {
      setJustSaved(false);
      setSavedAtMs(undefined);
      return;
    }
    if (before !== "saving") return;
    setSavedAtMs(Date.now());
    setJustSaved(true);
    const timer = window.setTimeout(() => setJustSaved(false), JUST_SAVED_MS);
    return () => window.clearTimeout(timer);
  }, [kind]);
  if (!state) return null;
  const indicator = saveIndicatorOf(
    state,
    attention,
    justSaved,
    retriesInPlace,
    { download: isHost ? download : undefined, savedAtMs },
  );
  return state.kind === "unreachable" && savedAt !== null
    ? { ...indicator, savedAt }
    : indicator;
}
