import { useCallback, useEffect, useMemo, useState } from "react";
import { useDawStore } from "../../state/dawStore";
import type { OutputId } from "../../types/stage";
import { readDeliverOutput, writeDeliverOutput } from "../../utils/stagePref";
import { toastCopy } from "../../utils/toastCatalog";
import { outputFactsOf, resolveOpen, wholeEpisodeFacts } from "./outputFacts";
import { nextOutput, outputRows } from "./outputLogic";

/** Rows still loading may hold the default open this long, as "Still loading…" waits elsewhere. */
const STILL_LOADING_MS = 4000;

type Input = {
  /** Off outside the wide layout, so nothing is latched or stored there. */
  enabled: boolean;
  /** Where the person's pick is kept; share keys are refused by the helper. */
  projectPath?: string | null;
  whole: Parameters<typeof wholeEpisodeFacts>[0];
  facts: Omit<Parameters<typeof outputFactsOf>[0], "whole">;
};

/**
 * The rail's rows, Next, and the open output. The first default (the stored
 * pick, else Next once rows settle, else Episode file) is latched into the
 * store, so a later Next never moves the bench; only a person's pick is
 * written to this device.
 */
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
  const open = resolveOpen({
    view: view.open,
    stored,
    visible: rows.map((row) => row.id),
    next,
    loading: waiting && !stalled,
  });
  useEffect(() => {
    if (!enabled || open === null || open === view.open) return;
    setDeliverView({ open, openedBy: open === stored ? "person" : "default" });
  }, [enabled, open, view.open, stored, setDeliverView]);
  const openOutput = useCallback(
    (id: OutputId, focusBench = false) => {
      setDeliverView({ open: id, openedBy: "person" });
      if (projectPath) writeDeliverOutput(projectPath, id);
      if (focusBench) requestBenchFocus();
    },
    [projectPath, setDeliverView, requestBenchFocus],
  );
  return { rows, next, open, openOutput };
}

/** The rail's Copy notes: copies in place and says so once. */
export async function copyShowNotes(notesHtml: string): Promise<void> {
  const { announceStatus } = useDawStore.getState();
  try {
    await navigator.clipboard.writeText(notesHtml);
    announceStatus(toastCopy("deliver.copiedNotes"));
  } catch {
    announceStatus(toastCopy("deliver.copyFailed", "notes"), { tone: "error" });
  }
}
