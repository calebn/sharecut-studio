import {
  type ReactNode,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
} from "react";
import type { DeliverExportStatus } from "../../api";
import { formatBytes, ModelNeedRow, useModelNeedFocus } from "../../models";
import { ScrubField } from "../../system/ScrubField";
import { Skeleton } from "../../system/Skeleton";
import { StatusRow } from "../../system/StatusRow";
import {
  Button,
  Field,
  InlineError,
  SegmentedControl,
  ToggleButton,
} from "../../ui";
import { DeliverSection } from "./DeliverSection";
import {
  afterExportOf,
  type DeliverFiles,
  exportStands,
  filesOfKinds,
  type NamedExportFiles,
} from "./deliverFiles";
import {
  clampPart,
  type EpisodeSettings,
  type ExportOptions,
  type ExportState,
  estimateBytes,
  exportBlocker,
  FORMATS,
  type FormatId,
  partSeconds,
  plural,
  staleTitle,
} from "./deliverLogic";
import { EpisodeLoudness } from "./EpisodeLoudness";
import { formatLufsValue } from "./outputLogic";

function formatDbValue(db: number): string {
  const abs = Math.abs(db);
  const num = Number.isInteger(abs) ? String(abs) : abs.toFixed(1);
  return `${db < 0 ? "−" : ""}${num} dB`;
}

import { ExportButton } from "./ExportButton";
import { ExportedFiles } from "./ExportedFiles";
import { InThisExport, type InThisExportProps } from "./InThisExport";
import { scrollportOf } from "./scrollportOf";

type Props = {
  settings: EpisodeSettings;
  /** Episode length in seconds. */
  total: number;
  /** Where files go, as a folder name. */
  saveTo?: string;
  exportState: ExportState;
  /** The audio and chapters files the export folder holds. */
  files?: DeliverFiles;
  namedFiles?: NamedExportFiles;
  /** Cuts still waiting for a decision; an export does not contain them. */
  pendingCuts?: number;
  state?: "ready" | "loading";
  /** The Export button lives in the phone dock instead of here. */
  dock?: boolean;
  foot?: boolean;
  runningPart?: boolean;
  options?: ExportOptions;
  hasTranscriptSection: boolean;
  onSettings: (next: EpisodeSettings) => void;
  /** Without it the Saves to line is not shown. */
  onChangeFolder?: () => void;
  onExport: () => void;
  onCancel?: () => void;
  exportStatus?: DeliverExportStatus | null;
  onFixPeaks?: () => void;
  focusPartInSeq?: number;
  onFocusPartInHandled?: () => void;
  manifest?: InThisExportProps;
  children?: ReactNode;
};

export function EpisodeFile({
  settings,
  total,
  saveTo = "",
  exportState,
  files,
  namedFiles,
  pendingCuts = 0,
  state = "ready",
  dock = false,
  foot = false,
  runningPart = false,
  options = {},
  hasTranscriptSection,
  onSettings,
  onChangeFolder,
  onExport,
  onCancel,
  exportStatus = null,
  onFixPeaks,
  focusPartInSeq = 0,
  onFocusPartInHandled,
  manifest,
  children,
}: Props) {
  const partSectionRef = useRef<HTMLDivElement>(null);
  const seenPartFocusSeq = useRef(0);
  useLayoutEffect(() => {
    if (focusPartInSeq <= 0 || focusPartInSeq === seenPartFocusSeq.current)
      return;
    if (state === "loading") return;
    if (options.range === false) {
      seenPartFocusSeq.current = focusPartInSeq;
      onFocusPartInHandled?.();
      return;
    }
    if (settings.part.mode !== "part") {
      onSettings({
        ...settings,
        part: {
          mode: "part",
          start: 0,
          end: Math.min(total, 60),
        },
      });
      return;
    }
    const input = partSectionRef.current?.querySelector<HTMLElement>(
      '[role="spinbutton"], input',
    );
    if (!input) return;
    seenPartFocusSeq.current = focusPartInSeq;
    input.focus();
    input.scrollIntoView?.({ block: "nearest" });
    onFocusPartInHandled?.();
  }, [
    focusPartInSeq,
    onFocusPartInHandled,
    onSettings,
    options.range,
    settings,
    state,
    total,
  ]);
  const hostedLoudness = options.loudness || undefined;
  const part = settings.part.mode === "part" ? settings.part : null;
  const named =
    !part && hostedLoudness !== undefined && hostedLoudness.choice !== null;
  const loudnessNote = useId();
  const note = named
    ? "This export includes audio only."
    : "Available captions and transcript are included with every audio export." +
      (hasTranscriptSection ? " Choose more files in Transcript below." : "");
  const wavNote = useId();
  const runningBlock = useRef<HTMLDivElement>(null);
  const running = exportState.phase === "running";
  const hasEpisodeFiles = Boolean(
    files?.files.some(
      (file) =>
        (file.kind === "audio" && !file.id.startsWith("clips/")) ||
        file.kind === "chapters",
    ),
  );
  const showingPreviousFiles =
    hasEpisodeFiles &&
    (exportState.phase === "failed" ||
      (exportState.phase === "cancelled" && !exportState.when));
  const wasRunning = useRef(running);
  useEffect(() => {
    const starting = running && !wasRunning.current;
    wasRunning.current = running;
    const block = runningBlock.current;
    if (!starting || !block || foot) return;
    if (dock) {
      block.scrollIntoView?.({ block: "center" });
      return;
    }
    const scrollport = scrollportOf(block);
    if (!scrollport) return;
    const bounds = block.getBoundingClientRect();
    if (bounds.top < scrollport.top) {
      scrollport.node.scrollTop += bounds.top - scrollport.top;
    } else if (bounds.bottom > scrollport.bottom) {
      scrollport.node.scrollTop += bounds.bottom - scrollport.bottom;
    }
  }, [running, dock, foot]);
  const asking = exportState.phase === "needs-model";
  const needPanel = useModelNeedFocus(asking);
  if (state === "loading") {
    return (
      <DeliverSection title="Episode file">
        <Skeleton layout="list" rows={4} />
      </DeliverSection>
    );
  }
  const seconds = partSeconds(settings.part, total);
  const formats = options.formats ?? FORMATS;
  const missing = settings.formats.filter(
    (key) => !formats.some((format) => format.id === key),
  );
  const blocker = exportBlocker(settings, exportState, options, total);
  const toggleFormat = (id: FormatId) =>
    onSettings({
      ...settings,
      formats: settings.formats.includes(id)
        ? settings.formats.filter((f) => f !== id)
        : [...settings.formats, id],
    });
  const captionNote = (
    <p className="dv-note" id={loudnessNote}>
      {note}
    </p>
  );
  const projectLoudnessNote =
    !named && options.loudnessNote ? (
      <p className="dv-note">
        {options.loudnessNote} The target mirrors the loudness setting in
        Prepare.
      </p>
    ) : null;
  const hideSettings = options.hideSettings === true;
  const formatControls = hideSettings ? null : options.loading ? (
    <p className="dv-note" role="status">
      Loading export settings…
    </p>
  ) : (
    <div className="dv-chips" role="group" aria-label="Formats">
      {options.wavAlwaysWritten ? (
        <ToggleButton
          pressed
          disabledReason="Always written."
          aria-describedby={wavNote}
        >
          WAV
        </ToggleButton>
      ) : null}
      {missing.map((key) => (
        <ToggleButton key={key} pressed onClick={() => toggleFormat(key)}>
          {key.toUpperCase()} · unavailable
        </ToggleButton>
      ))}
      {formats.map((format) => (
        <ToggleButton
          key={format.id}
          pressed={settings.formats.includes(format.id)}
          disabledReason={
            !settings.formats.includes(format.id)
              ? format.unavailableReason
              : undefined
          }
          onClick={() => toggleFormat(format.id)}
        >
          {format.label}
          {format.unavailableReason ? " · unavailable" : ""}
          <span className="sys-mono dv-chip-size">
            {formatBytes(estimateBytes(format.id, seconds, formats))}
          </span>
        </ToggleButton>
      ))}
    </div>
  );
  return (
    <DeliverSection title="Episode file">
      {manifest ? <InThisExport {...manifest} /> : null}
      {formatControls}
      {hideSettings
        ? null
        : formats
            .filter(
              (format) =>
                format.unavailableReason ||
                (settings.formats.includes(format.id) && format.guidance),
            )
            .map((format) => (
              <p key={format.id} className="dv-note">
                {format.unavailableReason
                  ? `${format.label}: ${format.unavailableReason}`
                  : format.guidance}
              </p>
            ))}
      {!hideSettings && options.wavAlwaysWritten && !options.loading ? (
        <p id={wavNote} className="dv-note">
          {named
            ? "A lossless WAV is included with this export."
            : "WAV is the lossless master and is written with every export."}
        </p>
      ) : null}
      {!hideSettings && options.settingsError ? (
        <InlineError
          message={`Export settings did not load: ${options.settingsError}. Export uses this project's saved formats.`}
        />
      ) : null}
      {hideSettings ? null : captionNote}
      <EpisodeLoudness
        settings={settings}
        hostedLoudness={hostedLoudness}
        partMode={part !== null}
        options={options}
        loudnessNoteId={loudnessNote}
        projectLoudnessNote={projectLoudnessNote}
        onSettings={onSettings}
      />

      {hideSettings || options.range === false ? null : (
        <>
          <div className="dv-field">
            <span className="dv-field-label">Range</span>
            <SegmentedControl label="Range">
              <ToggleButton
                quiet
                pressed={settings.part.mode === "whole"}
                onClick={() =>
                  onSettings({ ...settings, part: { mode: "whole" } })
                }
              >
                Whole episode
              </ToggleButton>
              <ToggleButton
                quiet
                pressed={settings.part.mode === "part"}
                onClick={() =>
                  settings.part.mode === "part"
                    ? undefined
                    : onSettings({
                        ...settings,
                        part: {
                          mode: "part",
                          start: 0,
                          end: Math.min(total, 60),
                        },
                      })
                }
              >
                Part…
              </ToggleButton>
            </SegmentedControl>
          </div>
          {part ? (
            <>
              <div ref={partSectionRef} className="dv-part">
                <div className="dv-part-field">
                  <span className="dv-part-label" aria-hidden="true">
                    In
                  </span>
                  <ScrubField
                    label="In"
                    value={part.start}
                    min={0}
                    max={total}
                    step={0.1}
                    unit="s"
                    decimals={2}
                    commitOnUnmount
                    onCommit={(start) =>
                      settings.part.mode === "part" &&
                      onSettings({
                        ...settings,
                        part: clampPart({ ...settings.part, start }, total),
                      })
                    }
                  />
                </div>
                <div className="dv-part-field">
                  <span className="dv-part-label" aria-hidden="true">
                    Out
                  </span>
                  <ScrubField
                    label="Out"
                    value={part.end}
                    min={0}
                    max={total}
                    step={0.1}
                    unit="s"
                    decimals={2}
                    commitOnUnmount
                    onCommit={(end) =>
                      settings.part.mode === "part" &&
                      onSettings({
                        ...settings,
                        part: clampPart(
                          { ...settings.part, end },
                          total,
                          "end",
                        ),
                      })
                    }
                  />
                </div>
              </div>
              <Field
                label="Part name"
                hint="Leave blank to use the next Part number."
              >
                {(control) => (
                  <input
                    {...control}
                    className="ui-control"
                    type="text"
                    value={part.name ?? ""}
                    onChange={(event) =>
                      onSettings({
                        ...settings,
                        part: { ...part, name: event.currentTarget.value },
                      })
                    }
                  />
                )}
              </Field>
            </>
          ) : null}
        </>
      )}

      {onChangeFolder ? (
        <p className="dv-save">
          Saves to <span className="sys-mono">{saveTo}</span>
          <Button variant="link" onClick={onChangeFolder}>
            Change
          </Button>
        </p>
      ) : null}

      {exportState.phase === "needs-model" ? (
        <div ref={needPanel}>
          <ModelNeedRow model={exportState.model} />
        </div>
      ) : null}
      {exportState.phase === "running" && foot ? (
        <p className="dv-note">
          You can leave this page. The export keeps going and the status bar
          shows its progress.
        </p>
      ) : exportState.phase === "running" ? (
        <div ref={runningBlock} className="dv-section">
          <StatusRow
            state="running"
            title="Exporting"
            detail={exportState.detail}
            progress={exportState.progress ?? undefined}
            action={
              onCancel
                ? {
                    label: "Cancel export",
                    onAction: onCancel,
                    disabledReason: exportState.cancelReason,
                    focusKey: "export:cancel",
                    focusThen: "export:primary export:retry export:run",
                  }
                : undefined
            }
          />
          <p className="dv-note">
            You can leave this page. The export keeps going and the status bar
            shows its progress.
          </p>
          {exportState.cancelError ? (
            <InlineError
              message={`Cancel failed: ${exportState.cancelError}`}
            />
          ) : null}
        </div>
      ) : null}
      {exportState.phase === "failed" ? (
        <StatusRow
          state="failed"
          title="Export failed"
          detail={exportState.cause}
          action={
            options.onExportAgain
              ? {
                  label: "Try again",
                  onAction: options.onExportAgain,
                  disabledReason: blocker,
                  focusKey: "export:retry",
                  focusThen: "export:cancel export:run",
                }
              : undefined
          }
        />
      ) : null}
      {exportState.phase === "cancelled" ? (
        <StatusRow
          state={exportState.when ? "done" : "needs-you"}
          title={exportState.when ? "Exported" : "Export cancelled"}
          detail={exportState.detail}
          action={
            options.onExportAgain
              ? {
                  label: "Export again",
                  onAction: options.onExportAgain,
                  disabledReason: blocker,
                  focusKey: "export:retry",
                  focusThen: "export:cancel export:primary export:run",
                }
              : undefined
          }
        />
      ) : null}
      {exportStatus?.marker_only_exporting &&
      exportState.phase !== "running" ? (
        <div className="dv-section">
          <StatusRow
            state="running"
            title="Exporting"
            detail="An export is running in another window."
          />
        </div>
      ) : null}
      {exportState.phase === "stale" ? (
        <StatusRow
          state="needs-you"
          title={(() => {
            const base = staleTitle(exportState, {
              namedFiles: Boolean(namedFiles),
              loudnessChoice: hostedLoudness?.choice,
            });
            const changed = exportStatus?.master_qc?.loudness_changed_lufs;
            return changed != null
              ? `${base} · loudness changed to ${formatLufsValue(changed)}`
              : base;
          })()}
          detail={exportState.summary ?? `Last export ${exportState.when}`}
          action={{
            label: "Export again",
            onAction: onExport,
            disabledReason: blocker,
            focusKey: "export:stale-rerun",
            focusThen: "export:cancel export:primary export:run",
          }}
        />
      ) : null}
      {exportState.phase !== "running" &&
      exportState.phase !== "failed" &&
      exportState.phase !== "confirming" &&
      exportState.phase !== "needs-model" &&
      exportStatus?.currency === "needs_redoing" ? (
        <StatusRow
          state="needs-you"
          title={
            exportStatus.master_qc?.too_loud
              ? "Too loud in places"
              : "Export needs redoing"
          }
          detail="Export again so the episode files are complete."
          action={{
            label: "Export again",
            onAction: onExport,
            disabledReason: blocker,
            focusKey: "export:needs-redo",
          }}
        />
      ) : null}
      {exportStatus?.master_qc?.too_loud &&
      exportStatus.master_qc.measured_true_peak_db != null &&
      exportStatus.master_qc.target_true_peak_db != null ? (
        <StatusRow
          state="needs-you"
          title="Too loud in places"
          detail={`Loudest point ${formatDbValue(exportStatus.master_qc.measured_true_peak_db)}, over the ${formatDbValue(exportStatus.master_qc.target_true_peak_db)} limit`}
          action={
            onFixPeaks
              ? {
                  label: "Fix",
                  name: "Fix loudest point",
                  onAction: onFixPeaks,
                }
              : undefined
          }
        />
      ) : null}
      {exportState.phase === "done" || exportState.phase === "unconfirmed" ? (
        <>
          <StatusRow
            state="done"
            title="Exported"
            detail={exportState.summary ?? `Last export ${exportState.when}`}
          />
          {exportState.phase === "unconfirmed" ? (
            <p className="dv-note">
              Current export settings could not be checked.
            </p>
          ) : null}
        </>
      ) : null}
      {exportState.phase === "part-done" ? (
        <StatusRow state="done" title="Exported" detail={exportState.summary} />
      ) : null}
      {"measured" in exportState && exportState.measured ? (
        <p className="dv-note">{exportState.measured}</p>
      ) : null}

      {dock || foot ? null : (
        <ExportButton
          exporting={running}
          showShortcut={!part}
          blocker={blocker}
          after={afterExportOf(
            part || namedFiles ? undefined : files,
            exportStands(exportState, exportStatus?.currency, runningPart),
          )}
          onExport={onExport}
        />
      )}

      {namedFiles ? (
        <NamedFiles result={namedFiles} />
      ) : files ? (
        <>
          {showingPreviousFiles ? (
            <h3 className="dv-file-group-title">Previously exported files</h3>
          ) : null}
          <ExportedFiles
            {...filesOfKinds(files, ["audio", "chapters"], running)}
          />
          {files.folder &&
          (hasEpisodeFiles || files.files.some((f) => f.kind === "part")) ? (
            <p className="dv-note dv-saved-in">
              Saved in <span className="sys-mono">{files.folder}</span>
            </p>
          ) : null}
          {pendingCuts > 0 &&
          hasEpisodeFiles &&
          !showingPreviousFiles &&
          !running ? (
            <p className="dv-note">
              {plural(pendingCuts, "pending cut")}{" "}
              {pendingCuts === 1 ? "is" : "are"} not in this export
            </p>
          ) : null}
          <PartFiles files={files} running={running} />
          <ExportedFiles
            {...filesOfKinds(files, ["bounce"], running)}
            grouped
          />
        </>
      ) : null}
      {children}
    </DeliverSection>
  );
}

function PartFiles({
  files,
  running,
}: {
  files: DeliverFiles;
  running: boolean;
}) {
  const heading = useId();
  const parts = filesOfKinds(files, ["part"], running);
  if (parts.files.length === 0) return null;
  return (
    <div className="dv-file-group" role="group" aria-labelledby={heading}>
      <h3 className="dv-file-group-title" id={heading}>
        Parts
      </h3>
      <ExportedFiles
        {...parts}
        grouped="label"
        largeFileNote="A Part is large. Use Wi-Fi, or choose the MP3."
        staleLabel="Export is out of date"
      />
    </div>
  );
}

function NamedFiles({ result }: { result: NamedExportFiles }) {
  const heading = useId();
  if (result.state === "unpublished") return null;
  return (
    <div className="dv-file-group" role="group" aria-labelledby={heading}>
      <h3 className="dv-file-group-title" id={heading}>
        {result.label}
      </h3>
      {result.state === "ready" ? (
        <ExportedFiles
          {...result.rows}
          staleLabel="Export is out of date"
          largeFileNote="This export includes a large file. Use Wi-Fi to download it."
        />
      ) : result.state === "loading" ? (
        <p className="dv-note">Loading exported files…</p>
      ) : (
        <>
          <InlineError
            message={
              result.state === "missing"
                ? "Some files from this export are missing."
                : "Exported files could not be loaded."
            }
          />
          <Button variant="link" onClick={result.reload}>
            Refresh files
          </Button>
        </>
      )}
    </div>
  );
}
