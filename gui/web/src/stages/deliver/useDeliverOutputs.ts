import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
} from "react";
import { useDawStore } from "../../state/dawStore";
import type { OutputId, StageId } from "../../types/stage";
import { readDeliverOutput, writeDeliverOutput } from "../../utils/stagePref";
import { toastCopy } from "../../utils/toastCatalog";
import { outputFactsOf, resolveOpen, wholeEpisodeFacts } from "./outputFacts";
import { nextOutput, outputRows } from "./outputLogic";

const STILL_LOADING_MS = 4000;

type Input = {
  enabled: boolean;
  projectPath?: string | null;
  whole: Parameters<typeof wholeEpisodeFacts>[0];
  facts: Omit<Parameters<typeof outputFactsOf>[0], "whole">;
};

export function useDeliverOutputs({
  enabled,
  projectPath,
  whole,
  facts,
}: Input) {
  const rows = outputRows(
    outputFactsOf({ ...facts, whole: wholeEpisodeFacts(whole) }),
  );
  const next = nextOutput(rows);
  const view = useDawStore((s) => s.deliverView);
  const setDeliverView = useDawStore((s) => s.setDeliverView);
  const requestBenchFocus = useDawStore((s) => s.requestBenchFocus);
  const stored = useMemo(
    () => (projectPath ? readDeliverOutput(projectPath) : null),
    [projectPath],
  );
  const waiting =
    enabled &&
    rows.some((row) => row.state === "queued" && row.attention === "wait");
  const [stalled, setStalled] = useState(false);
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setTimeout(() => setStalled(true), STILL_LOADING_MS);
    return () => window.clearTimeout(timer);
  }, [waiting]);
  const visibleIds = rows.map((row) => row.id);
  const open = resolveOpen({
    view: view.open,
    stored,
    visible: visibleIds,
    next,
    loading: waiting && !stalled,
    personOpened: view.personOpened,
  });
  const storedHidden = stored !== null && !visibleIds.includes(stored);
  const viewHidden = view.open !== null && !visibleIds.includes(view.open);
  useLayoutEffect(() => {
    if (!enabled || open === null || open === view.open) return;
    if (viewHidden || (view.open === null && storedHidden)) return;
    setDeliverView({ open });
  }, [enabled, open, view.open, storedHidden, viewHidden, setDeliverView]);
  const openOutput = useCallback(
    (
      id: OutputId,
      focusBench = false,
      extra?: { fromFeed?: boolean; origin?: StageId | null },
    ) => {
      useDawStore.getState().setPendingDeliverItem(null);
      setDeliverView({
        open: id,
        pageOpen: true,
        personOpened: true,
        fromFeed: extra?.fromFeed ?? false,
        origin: extra?.origin ?? null,
      });
      if (projectPath) writeDeliverOutput(projectPath, id);
      if (focusBench) requestBenchFocus();
    },
    [projectPath, setDeliverView, requestBenchFocus],
  );
  return { rows, next, open, openOutput };
}

export async function copyShowNotes(notesHtml: string): Promise<void> {
  const { announceStatus } = useDawStore.getState();
  try {
    await navigator.clipboard.writeText(notesHtml);
    announceStatus(toastCopy("deliver.copiedNotes"));
  } catch {
    announceStatus(toastCopy("deliver.copyFailed", "notes"), { tone: "error" });
  }
}
