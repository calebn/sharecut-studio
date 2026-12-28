import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { type DawFormat, JobCancelledError, loadDawFormats } from "../../api";
import { JobProgressRow } from "../../feedback/JobProgressRow";
import { fileIdsOf } from "../../services/bounceResultAction";
import {
  dawStartPending,
  exportDawSession,
} from "../../stage/hosts/runDawExport";
import { useDawStore } from "../../state/dawStore";
import { Button } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import { errorMessage } from "../../utils/apiError";
import { isPipelineRunning, lateCancelCopy } from "../../utils/pipeline";
import { DeliverSection } from "./DeliverSection";
import { type DeliverFiles, filesOfKinds } from "./deliverFiles";
import { ExportedFiles } from "./ExportedFiles";

const destinations = {
  rpp: {
    name: "REAPER (RPP)",
    help: "Opened, edited and played in REAPER 7.86 on Linux. Fade lengths use linear curves. Extract the ZIP and keep the media folder beside the RPP.",
  },
  aaf: {
    name: "AAF",
    help: "Imported, edited and played in Logic Pro 12.4 and Ardour 8.12. Pro Tools import is unverified. Extract the AAF from the ZIP. Audio is embedded. Clip fades, gain, volume points and mute are omitted.",
  },
  sesx: {
    name: "Adobe Audition (SESX)",
    help: "An independent reader checked clip timing and media references. Opening and playing the session in Audition is unverified. Gain, volume points and mute are omitted. Extract the ZIP and keep the media folder beside the SESX.",
  },
} satisfies Record<DawFormat, { name: string; help: string }>;

type Run =
  | { phase: "idle" | "running" }
  | { phase: "failed"; message: string }
  | { phase: "done"; id: string | undefined };
type Props = {
  projectPath: string;
  files: DeliverFiles;
  reload: () => void;
  fileLoad: "ready" | "loading" | "error";
  saveBlocker?: string;
  filesRunning: boolean;
  focusFormatSeq?: number;
  onFocusFormatHandled?: () => void;
};

export function DawSession({
  projectPath,
  files,
  reload,
  fileLoad,
  saveBlocker,
  filesRunning,
  focusFormatSeq = 0,
  onFocusFormatHandled,
}: Props) {
  const field = useId();
  const selectRef = useRef<HTMLSelectElement>(null);
  const seenFocusSeq = useRef(0);
  useLayoutEffect(() => {
    if (focusFormatSeq <= 0 || focusFormatSeq === seenFocusSeq.current) return;
    seenFocusSeq.current = focusFormatSeq;
    selectRef.current?.focus();
    selectRef.current?.scrollIntoView?.({ block: "nearest" });
    onFocusFormatHandled?.();
  }, [focusFormatSeq, onFocusFormatHandled]);
  const [format, setFormat] = useState<DawFormat>();
  const [formats, setFormats] =
    useState<Awaited<ReturnType<typeof loadDawFormats>>>();
  const [readFailed, setReadFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [run, setRun] = useState<Run>({ phase: "idle" });
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const checking = format !== undefined;
  useEffect(() => {
    if (!checking) return;
    const watch = new AbortController();
    loadDawFormats(projectPath, watch.signal).then(
      (available) => {
        if (!watch.signal.aborted) setFormats(available);
      },
      () => {
        if (!watch.signal.aborted) setReadFailed(true);
      },
    );
    return () => watch.abort();
  }, [projectPath, checking, attempt]);
  const activity = useDawStore((s) => s.activityJob);
  const starting = useDawStore(dawStartPending);
  const job =
    activity?.kind === "daw_export" && activity.project_path === projectPath
      ? activity
      : null;
  const runningJob = job && isPipelineRunning(job) ? job : null;
  const busy = run.phase === "running" || starting || runningJob !== null;
  const terminal = job && !runningJob ? job.id : null;
  useEffect(() => {
    if (terminal) reload();
  }, [terminal, reload]);
  const blocker = busy
    ? "Exporting the saved timeline…"
    : !format
      ? "Choose a DAW format."
      : (saveBlocker ??
        (filesRunning ? "An audio export is running." : undefined) ??
        (!formats
          ? readFailed
            ? "Could not check DAW formats."
            : "Checking available formats…"
          : (formats[format] ?? undefined)));
  const reason = useDisabledReasonNote(blocker, "dv-note");
  async function start() {
    if (!format || blocker) return;
    setRun({ phase: "running" });
    try {
      const id = await exportDawSession(projectPath, format);
      if (mounted.current) setRun({ phase: "done", id });
    } catch (error) {
      if (mounted.current)
        setRun(
          error instanceof JobCancelledError
            ? { phase: "idle" }
            : { phase: "failed", message: errorMessage(error) },
        );
    } finally {
      if (mounted.current) reload();
    }
  }
  const rows = filesOfKinds(files, ["daw"], filesRunning);
  const missing =
    run.phase === "done" && !rows.files.some((file) => file.id === run.id);
  return (
    <DeliverSection title="Editable DAW session">
      <p className="dv-note">
        Experimental. Transfer the saved tracks and clips to another editor.
        Transcripts, comments, undo history and effects stay in ShareCut. For
        the rendered mix, use WAV in Episode file.
      </p>
      <div className="dv-field">
        <label className="dv-field-label" htmlFor={field}>
          DAW format
        </label>
        <select
          ref={selectRef}
          id={field}
          className="ui-control"
          value={format ?? ""}
          disabled={busy}
          onChange={(event) => {
            const value = event.target.value;
            setFormat(
              value === "rpp" || value === "aaf" || value === "sesx"
                ? value
                : undefined,
            );
            setRun({ phase: "idle" });
          }}
        >
          <option value="">Choose a format</option>
          {Object.entries(destinations).map(([value, item]) => (
            <option key={value} value={value}>
              {item.name}
            </option>
          ))}
        </select>
      </div>
      {format ? <p className="dv-note">{destinations[format].help}</p> : null}
      <div className="dv-primary">
        <Button
          disabledReason={blocker}
          {...reason.describedBy}
          onClick={() => void start()}
        >
          Export DAW session
        </Button>
        {reason.note}
        {readFailed && !formats ? (
          <Button
            onClick={() => {
              setReadFailed(false);
              setAttempt(attempt + 1);
            }}
          >
            Check formats again
          </Button>
        ) : null}
      </div>
      {busy ? (
        <JobProgressRow
          title="Exporting DAW session"
          job={runningJob}
          cancellingCopy="Cancelling. Session audio preparation may need to finish first."
          onCancelFailed={(message) => setRun({ phase: "failed", message })}
        />
      ) : null}
      {!busy && job?.status === "cancelled" ? (
        <p className="dv-note">
          {fileIdsOf(job).length === 1
            ? lateCancelCopy("DAW session exported.")
            : "DAW export cancelled."}
        </p>
      ) : null}
      {run.phase === "failed" ? (
        <p className="dv-note" role="alert">
          {run.message}
        </p>
      ) : null}
      {run.phase === "done" ? (
        <p className="dv-note">
          {missing
            ? fileLoad === "loading"
              ? "Finding the exported session…"
              : "Could not find the exported session."
            : "DAW session exported."}
        </p>
      ) : null}
      {missing && fileLoad !== "loading" ? (
        <Button onClick={reload}>Refresh files</Button>
      ) : null}
      <ExportedFiles
        {...rows}
        largeFileNote="The session contains the source audio. Use Wi-Fi to download it."
      />
    </DeliverSection>
  );
}
