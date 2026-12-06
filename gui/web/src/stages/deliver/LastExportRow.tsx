import { useEffect, useState } from "react";
import { StatusRow, type StatusRowProps } from "../../system/StatusRow";
import { DeliverSection } from "./DeliverSection";
import type { DeliverFiles } from "./deliverFiles";
import { archiveLabel, RUNNING_REASON } from "./exportedFileModel";
import { lastExportSummaryOf } from "./lastExport";

const REFRESH_MS = 60_000;

type Props = {
  files?: DeliverFiles;
  running?: boolean;
  /** Fixed reference timestamp in ms for deterministic rendering in tests and stories. */
  nowMs?: number;
};

/** Persisted "Last export" history row backed by the server's exported-files listing. */
export function LastExportRow({ files, running = false, nowMs }: Props) {
  const [wallNowMs, setWallNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (nowMs !== undefined) return;
    const id = window.setInterval(() => setWallNowMs(Date.now()), REFRESH_MS);
    return () => window.clearInterval(id);
  }, [nowMs]);

  const summary = lastExportSummaryOf(files, nowMs ?? wallNowMs);
  if (!summary) return null;

  const isRunning = Boolean(files?.exporting || running);
  const disabledReason = isRunning ? RUNNING_REASON : undefined;
  const { action } = summary;

  let buttonAction: StatusRowProps["action"];
  let linkAction: StatusRowProps["linkAction"];

  if (action.kind === "reveal") {
    buttonAction = {
      label: action.label,
      name: `Reveal last export, ${action.file.name}`,
      icon: "folder-open",
      disabledReason,
      onAction: () => files?.onReveal?.(action.file),
    };
  } else if (action.kind === "archive") {
    linkAction = {
      label: action.label,
      name: `Last export: ${archiveLabel(action.archive)}`,
      icon: "download",
      href: action.archive.href,
      download: action.archive.name,
      disabledReason,
      onClick: () => files?.onStarted?.(),
    };
  } else if (action.file.href) {
    linkAction = {
      label: action.label,
      name: `Download last export, ${action.file.name}`,
      icon: "download",
      href: action.file.href,
      download: action.file.name,
      disabledReason,
      onClick: () => files?.onStarted?.(),
    };
  }

  return (
    <DeliverSection title="Last export">
      <StatusRow
        state={summary.state}
        title={summary.title}
        detail={summary.detail}
        action={buttonAction}
        linkAction={linkAction}
      />
    </DeliverSection>
  );
}
