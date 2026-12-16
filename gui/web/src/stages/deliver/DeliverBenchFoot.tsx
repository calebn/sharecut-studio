import { useLayoutEffect, useRef } from "react";
import { useDawStore } from "../../state/dawStore";
import type { OutputId } from "../../types/stage";
import { Button } from "../../ui";
import {
  type OptionalOutputId,
  OUTPUT_TITLE,
  type OutputRow,
  thenTargetOf,
} from "./outputLogic";

type Props = {
  outputId: OutputId;
  skipped: boolean;
  canToggleSkip: boolean;
  thenTarget: OutputId | null;
  afterExport?: boolean;
  duplicateThenTarget?: boolean;
  onToggleSkip?: (skip: boolean) => void;
  onOpenOutput: (id: OutputId) => void;
};

/** Renders the bench footer for the currently open output, or null when none is open. */
export function StageDeliverBenchFoot({
  shownOutput,
  loading,
  rows,
  chaptersCount,
  skippableOutputs,
  afterExportLine,
  toggleSkip,
  openOutput,
}: {
  shownOutput: OutputId | null;
  loading: boolean;
  rows: readonly OutputRow[];
  chaptersCount: number;
  skippableOutputs?: readonly OptionalOutputId[];
  afterExportLine: boolean;
  toggleSkip: (id: OptionalOutputId, skip: boolean) => void;
  openOutput: (id: OutputId) => void;
}) {
  if (!shownOutput) return null;
  const byId = new Map(rows.map((r) => [r.id, r]));
  const shownRow = byId.get(shownOutput);
  const canToggleSkip = Boolean(
    shownOutput !== "episode" &&
      !loading &&
      shownRow?.holdsNothing &&
      (!skippableOutputs ||
        skippableOutputs.includes(shownOutput as OptionalOutputId)),
  );
  const thenTarget = thenTargetOf(shownOutput, rows);
  return (
    <DeliverBenchFoot
      outputId={shownOutput}
      skipped={Boolean(shownRow?.skipped)}
      canToggleSkip={canToggleSkip}
      thenTarget={thenTarget}
      afterExport={shownOutput === "episode" && afterExportLine}
      duplicateThenTarget={
        shownOutput === "episode" &&
        thenTarget === "chapters" &&
        chaptersCount === 0 &&
        !byId.get("chapters")?.skipped
      }
      onToggleSkip={(skip) => {
        if (shownOutput !== "episode") toggleSkip(shownOutput, skip);
      }}
      onOpenOutput={openOutput}
    />
  );
}

/** Optional-output Skip/Include control and "Then:" / "After export:" navigation at a bench's end. */
export function DeliverBenchFoot({
  outputId,
  skipped,
  canToggleSkip,
  thenTarget,
  afterExport = false,
  duplicateThenTarget = false,
  onToggleSkip,
  onOpenOutput,
}: Props) {
  const footRef = useRef<HTMLDivElement>(null);
  const includeRef = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<"include" | "heading" | null>(null);
  const prevSkipped = useRef(skipped);

  useLayoutEffect(() => {
    if (prevSkipped.current === skipped) return;
    prevSkipped.current = skipped;
    if (pendingFocus.current === "include" && skipped) {
      pendingFocus.current = null;
      includeRef.current?.focus();
    } else if (pendingFocus.current === "heading" && !skipped) {
      pendingFocus.current = null;
      const heading = footRef.current
        ?.closest(".dv-section")
        ?.querySelector<HTMLElement>(".dv-section-title");
      if (heading) heading.focus();
      else useDawStore.getState().requestBenchFocus();
    }
  }, [skipped]);

  const showSkip = canToggleSkip && Boolean(onToggleSkip);
  if (!showSkip && !thenTarget) return null;

  const prefix = afterExport ? "After export:" : "Then:";

  return (
    <div ref={footRef} className="dv-bench-foot">
      {showSkip ? (
        skipped ? (
          <Button
            ref={includeRef}
            variant="link"
            className="dv-bench-foot-btn"
            aria-label={`Include ${OUTPUT_TITLE[outputId]} in this episode`}
            onClick={() => {
              pendingFocus.current = "heading";
              onToggleSkip?.(false);
            }}
          >
            Include
          </Button>
        ) : (
          <Button
            variant="link"
            className="dv-bench-foot-btn"
            onClick={() => {
              pendingFocus.current = "include";
              onToggleSkip?.(true);
            }}
          >
            Skip for this episode
          </Button>
        )
      ) : null}
      {thenTarget ? (
        <p className="dv-then">
          <span className="dv-note">{prefix} </span>
          <Button
            variant="link"
            className="dv-bench-foot-btn dv-then-btn"
            aria-label={
              duplicateThenTarget
                ? `Go to ${OUTPUT_TITLE[thenTarget]} after export`
                : `Go to ${OUTPUT_TITLE[thenTarget]}`
            }
            onClick={() => onOpenOutput(thenTarget)}
          >
            {OUTPUT_TITLE[thenTarget]} <span aria-hidden="true">›</span>
          </Button>
        </p>
      ) : null}
    </div>
  );
}
