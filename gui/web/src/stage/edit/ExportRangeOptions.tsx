import { useContext, useId, useMemo, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  type BounceSource,
  bounceTracks,
  type ExportRangeChoices,
  type ExportScope,
  exportScopeOf,
  readExportRangeChoices,
  sourceFor,
  usableChoices,
  writeExportRangeChoices,
} from "../../edit/exportRange";
import { useDawStore } from "../../state/dawStore";
import { SplitRunContext } from "../../system/splitRun";
import type { ProjectView } from "../../types/project";
import { Button } from "../../ui/Button";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { ToggleButton } from "../../ui/ToggleButton";
import { toastCopy } from "../../utils/toastCatalog";
import { useBounceRun } from "../hosts/bounceRunnerContext";
import { Flow, useExportPresets } from "../hosts/exportFlowContext";

const SOURCES: readonly { id: BounceSource; label: string }[] = [
  { id: "mix", label: "Full mix" },
  { id: "selected", label: "Selected tracks" },
  { id: "soloed", label: "Soloed" },
];

const MIX_NEEDS_NO_TRACKS = "Deselect the tracks to export the full mix.";

function reasonFor(
  source: BounceSource,
  scope: ExportScope,
  project: ProjectView,
  solo: Readonly<Record<string, boolean>>,
): string | undefined {
  if (source === "mix" && scope.intervals === null && scope.trackIds.length)
    return MIX_NEEDS_NO_TRACKS;
  const found = bounceTracks(project, scope, source, solo);
  return found.ok ? undefined : found.reason;
}

/** A change is saved as it is made and applies to the next Export. */
export function ExportRangeOptions() {
  const { project, selection, solo } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      selection: s.selection,
      solo: s.soloTracks,
    })),
  );
  const [saved, setSaved] = useState<ExportRangeChoices>(
    readExportRangeChoices,
  );
  const presets = useExportPresets()?.catalogue.bounce;
  const flow = useContext(Flow);
  const formatsError = flow?.settingsError ?? null;
  const run = useContext(SplitRunContext);
  const exporting = useBounceRun().kind === "running";
  const noteId = useId();
  const scope = useMemo(() => {
    const found = project ? exportScopeOf(project, selection) : null;
    return found?.ok ? found.scope : null;
  }, [project, selection]);
  if (!project || !scope) return null;

  const choose = (next: ExportRangeChoices) => {
    setSaved(next);
    writeExportRangeChoices(next);
  };
  const shown = sourceFor(
    scope,
    usableChoices(project, scope, saved, solo).source,
  );
  const reasons = SOURCES.flatMap(({ id, label }) => {
    const reason = reasonFor(id, scope, project, solo);
    return reason ? [{ id, label, reason }] : [];
  });
  return (
    <>
      <SegmentedControl label="Source">
        {SOURCES.map(({ id, label }) => {
          const reason = reasons.find((r) => r.id === id)?.reason;
          return (
            <ToggleButton
              key={id}
              quiet
              pressed={shown === id}
              disabledReason={reason}
              aria-describedby={reason ? noteId : undefined}
              onClick={() => choose({ ...saved, source: id })}
            >
              {label}
            </ToggleButton>
          );
        })}
      </SegmentedControl>
      {reasons.length ? (
        <p id={noteId} className="export-dialog-note">
          {reasons.map((r) => `${r.label}: ${r.reason}`).join(" ")}
        </p>
      ) : null}
      {presets ? (
        <>
          <div
            className="export-dialog-formats"
            role="group"
            aria-label="Formats"
          >
            {presets.map((preset) => {
              const selected = saved.formats.includes(preset.key);
              const last = selected && saved.formats.length === 1;
              return (
                <ToggleButton
                  key={preset.key}
                  pressed={selected}
                  disabledReason={
                    last
                      ? "Choose another format first."
                      : !selected
                        ? (preset.unavailable_reason ?? undefined)
                        : undefined
                  }
                  onClick={() =>
                    choose({
                      ...saved,
                      formats: selected
                        ? saved.formats.filter((key) => key !== preset.key)
                        : [...saved.formats, preset.key],
                    })
                  }
                >
                  {preset.label}
                </ToggleButton>
              );
            })}
            {saved.formats
              .filter((key) => !presets.some((preset) => preset.key === key))
              .map((key) => (
                <ToggleButton
                  key={key}
                  pressed
                  disabledReason={
                    saved.formats.length === 1
                      ? "Choose another format first."
                      : undefined
                  }
                  onClick={() =>
                    choose({
                      ...saved,
                      formats: saved.formats.filter((value) => value !== key),
                    })
                  }
                >
                  {key.toUpperCase()} · unavailable
                </ToggleButton>
              ))}
          </div>
          {presets
            .filter(
              (preset) =>
                !preset.available || saved.formats.includes(preset.key),
            )
            .map((preset) => (
              <p key={preset.key} className="export-dialog-note">
                {preset.unavailable_reason
                  ? `${preset.label}: ${preset.unavailable_reason}`
                  : preset.guidance}
              </p>
            ))}
        </>
      ) : formatsError === null ? (
        <p className="export-dialog-note" role="status">
          {toastCopy("deliver.exportFormatsLoading")}
        </p>
      ) : (
        <div className="export-dialog-error">
          <p className="export-dialog-note" role="status">
            {toastCopy("deliver.exportFormatsFailed", formatsError)}
          </p>
          {flow?.reload ? (
            <Button onClick={() => flow.reload()}>Retry</Button>
          ) : null}
        </div>
      )}
      {run ? (
        <Button
          variant="primary"
          disabledReason={exporting ? "Exporting now." : undefined}
          onClick={run}
        >
          Export
        </Button>
      ) : null}
    </>
  );
}
