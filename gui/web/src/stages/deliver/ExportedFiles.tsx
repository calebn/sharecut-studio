import { type ReactNode, useId, useState } from "react";
import { formatBytes } from "../../models";
import type { FileAccess } from "../../services/hostFileAccess";
import { SystemIcon } from "../../system/SystemIcon";
import { Button } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import { whenText } from "../../utils/whenText";
import {
  type ExportedFile,
  groupByKind,
  groupParts,
  hasLargeFile,
  RUNNING_REASON,
  STALE_REASON,
} from "./exportedFileModel";

type Props = {
  files: readonly ExportedFile[];
  access: FileAccess;
  running?: boolean;
  /** `true` groups by kind; `"label"` groups the Parts by their label. */
  grouped?: boolean | "label";
  largeFileNote?: string;
  staleLabel?: string;
  onReveal?: (file: ExportedFile) => void;
  onSaveCopy?: (file: ExportedFile) => Promise<void>;
  onStarted?: (file: ExportedFile) => void;
};

function extOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot + 1);
}

function Row({
  file,
  access,
  running,
  describedBy,
  hideLabel,
  staleLabel,
  onReveal,
  onSaveCopy,
  onStarted,
}: Omit<Props, "files" | "grouped" | "largeFileNote"> & {
  file: ExportedFile;
  describedBy: Record<string, string>;
  hideLabel?: boolean;
}) {
  const [copying, setCopying] = useState(false);
  const verb = access === "reveal" ? "Reveal" : "Download";
  const reason = running
    ? RUNNING_REASON
    : access === "download" && !file.href
      ? STALE_REASON
      : undefined;
  const name = `${verb} ${file.name}, ${formatBytes(file.bytes)}`;
  const icon = (
    <SystemIcon
      name={access === "reveal" ? "folder-open" : "download"}
      size={16}
    />
  );
  return (
    <li className="dv-file-row" data-kind={file.kind}>
      <span className="dv-file-tile sys-mono" aria-hidden="true">
        {extOf(file.name)}
      </span>
      <span className="dv-file-text">
        <span className="dv-file-name sys-mono">{file.name}</span>
        <span className="dv-file-meta">
          {hideLabel
            ? null
            : file.exported_at
              ? `Exported ${whenText(new Date(file.exported_at))}`
              : file.label}
          <span
            className="sys-mono dv-file-bytes"
            data-lead={hideLabel ? "none" : undefined}
          >
            {formatBytes(file.bytes)}
          </span>
          {file.current ? null : (
            <span className="dv-file-stale">
              {staleLabel ??
                (file.kind === "audio"
                  ? "Export is out of date"
                  : "Edited since export")}
            </span>
          )}
        </span>
      </span>
      <span className="dv-file-actions">
        {access === "download" && file.href && !running ? (
          <a
            className="ui-control modifier-action dv-file-action"
            href={file.href}
            download={file.name}
            aria-label={name}
            onClick={() => onStarted?.(file)}
          >
            {icon}
            <span className="dv-file-verb">{verb}</span>
          </a>
        ) : (
          <Button
            className="dv-file-action"
            aria-label={name}
            disabledReason={reason}
            {...(reason ? describedBy : {})}
            onClick={() => onReveal?.(file)}
          >
            {icon}
            <span className="dv-file-verb">{verb}</span>
          </Button>
        )}
        {access === "reveal" && onSaveCopy ? (
          <Button
            className="dv-file-action"
            aria-label={`Save a copy of ${file.name}`}
            disabledReason={
              running
                ? RUNNING_REASON
                : copying
                  ? "Choose a folder to save this copy."
                  : undefined
            }
            {...(running ? describedBy : {})}
            onClick={() => {
              setCopying(true);
              void onSaveCopy(file).finally(() => setCopying(false));
            }}
          >
            <SystemIcon name="copy" size={16} />
            <span className="dv-file-verb">
              {copying ? "Saving copy…" : "Save a copy…"}
            </span>
          </Button>
        ) : null}
      </span>
    </li>
  );
}

function LabelGroup({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const heading = useId();
  return (
    <div className="dv-file-group" role="group" aria-labelledby={heading}>
      <h4 className="dv-file-group-title" id={heading}>
        {label}
      </h4>
      {children}
    </div>
  );
}

export function ExportedFiles({
  files,
  access,
  running = false,
  grouped = false,
  largeFileNote = "The master is large. Use Wi-Fi, or choose the listening file.",
  staleLabel,
  onReveal,
  onSaveCopy,
  onStarted,
}: Props) {
  const withheld =
    access === "download" && files.some((file) => !file.href) && !running;
  const { note: runningNote, describedBy } = useDisabledReasonNote(
    running ? RUNNING_REASON : withheld ? STALE_REASON : null,
    "dv-note",
  );
  if (files.length === 0) return null;
  const rows = (list: readonly ExportedFile[], hideLabel = false) => (
    <ul className="dv-files">
      {list.map((file) => (
        <Row
          key={file.id}
          file={file}
          access={access}
          running={running}
          describedBy={describedBy}
          hideLabel={hideLabel}
          staleLabel={staleLabel}
          onReveal={onReveal}
          onSaveCopy={onSaveCopy}
          onStarted={onStarted}
        />
      ))}
    </ul>
  );
  return (
    <div className="dv-exported">
      {grouped === "label"
        ? groupParts(files).map((group) => (
            <LabelGroup key={group.label} label={group.label}>
              {rows(group.files, true)}
            </LabelGroup>
          ))
        : grouped
          ? groupByKind(files).map((group) => (
              <div key={group.kind} className="dv-file-group">
                <h3 className="dv-file-group-title">{group.title}</h3>
                {rows(group.files)}
              </div>
            ))
          : rows(files)}
      {access === "download" && hasLargeFile(files) ? (
        <p className="dv-note">{largeFileNote}</p>
      ) : null}
      {runningNote}
    </div>
  );
}
