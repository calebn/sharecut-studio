import { useEffect, useId, useRef } from "react";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import type { SystemIconName } from "../system/icons";
import { SystemIcon } from "../system/SystemIcon";
import { BrandSymbol, Button } from "../ui";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import { shortfallSentence, type TakeShortfall } from "./recoveryShortfall";
import {
  type RecoveryPhase,
  type UseRecoveryUploadOptions,
  useRecoveryUpload,
} from "./upload/useRecoveryUpload";

function formatMegabytes(bytes: number): string {
  const safe = Math.max(0, bytes);
  if (safe === 0) return "0.0";
  const mb = safe / (1024 * 1024);
  return mb < 0.1 ? "0.1" : mb.toFixed(1);
}

function formatEta(seconds: number): string {
  if (seconds < 60) {
    return `about ${Math.max(1, Math.round(seconds))} s left`;
  }
  const minutes = Math.max(1, Math.round(seconds / 60));
  return `about ${minutes} min left`;
}

function statusLineText(
  phase: RecoveryPhase,
  sentBytes: number,
  totalBytes: number,
  etaSeconds: number | null,
): string {
  switch (phase) {
    case "waiting-connection":
      return "Waiting for connection";
    case "sending": {
      const sentMb = formatMegabytes(Math.min(sentBytes, totalBytes));
      const totalMb = formatMegabytes(totalBytes);
      const base = `Sending • ${sentMb} of ${totalMb} MB`;
      return etaSeconds !== null ? `${base} • ${formatEta(etaSeconds)}` : base;
    }
    case "verifying":
      return "Verifying";
    case "saved":
      return "Saved to project";
    case "paused": {
      if (totalBytes > 0) {
        const sentMb = formatMegabytes(Math.min(sentBytes, totalBytes));
        const totalMb = formatMegabytes(totalBytes);
        return `Paused • ${sentMb} of ${totalMb} MB`;
      }
      return "Paused";
    }
    case "host-offline":
      return "Waiting for host to come online";
    case "different-browser":
      return "No full-quality recording found in this browser or profile";
    case "unreadable-storage":
      return "Browser storage couldn't be read";
    case "no-takes":
      return "Nothing waiting to send";
    case "link-ended":
      return "Recovery link is no longer active";
    case "error":
      return "Couldn't finish sending";
  }
}

function phaseAnnouncementText(phase: RecoveryPhase): string {
  switch (phase) {
    case "waiting-connection":
      return "Waiting for connection";
    case "sending":
      return "Sending recording";
    case "verifying":
      return "Verifying";
    case "saved":
      return "Saved to project";
    case "paused":
      return "Sending paused";
    case "host-offline":
      return "Waiting for host to come online";
    case "different-browser":
      return "No full-quality recording found in this browser or profile";
    case "unreadable-storage":
      return "Browser storage couldn't be read";
    case "no-takes":
      return "Nothing to send";
    case "link-ended":
      return "This recovery link has ended";
    case "error":
      return "Couldn't finish sending";
  }
}

function phaseGlyph(phase: RecoveryPhase): SystemIconName {
  switch (phase) {
    case "saved":
    case "no-takes":
      return "circle-check";
    case "host-offline":
      return "cloud-off";
    case "paused":
      return "pause";
    case "different-browser":
    case "unreadable-storage":
    case "error":
      return "triangle-alert";
    case "link-ended":
      return "octagon-alert";
    case "waiting-connection":
    case "sending":
    case "verifying":
      return "send";
  }
}

function phaseHeading(phase: RecoveryPhase): string {
  if (phase === "saved") return "Saved to project";
  if (phase === "no-takes") return "Nothing to send";
  if (phase === "link-ended") return "This recovery link has ended";
  return "Recordings to send";
}

function phaseBody(
  phase: RecoveryPhase,
  hasLocalCopy: boolean,
  errorDetail: string | null,
): string {
  switch (phase) {
    case "waiting-connection":
      return "Checking what this device still holds and connecting to the host. Sending runs while this tab stays open.";
    case "sending":
      return "Sending runs while this tab stays open. Closing this tab pauses the transfer.";
    case "verifying":
      return "All parts transferred. Waiting for the host to confirm your file is saved to the project. Keep this tab open.";
    case "saved":
      return "Your full-quality recording is saved to the host's project. You can close this tab.";
    case "paused":
      return "Sending is paused. Your recording stays safely on this device until you resume while this tab stays open.";
    case "host-offline":
      return "Your recording is safe on this device. Sending will resume automatically when the host is online while this tab stays open.";
    case "different-browser":
      return "No full-quality recording files were found in this browser or profile. Open this same link in the browser and device you recorded on to finish sending.";
    case "unreadable-storage":
      return "Browser storage couldn't be read in this browser or profile. Open this link in the browser and device you recorded on, or check browser storage permissions, then retry.";
    case "no-takes":
      return "There are no recorded takes waiting to send for this link. You can close this tab.";
    case "link-ended":
      return hasLocalCopy
        ? "Ask the host for a fresh recovery link and open it in this same browser and device, or save a local copy now."
        : "Ask the host for a fresh recovery link if you still have recordings to send.";
    case "error":
      return (
        errorDetail ||
        "Couldn't finish sending your recording. Retry while this tab stays open, or save a local copy."
      );
  }
}

const SHORT_HEADING = "Part of your recording is missing";

/**
 * The saved page when the host holds every file but a take still lacks audio:
 * never "Saved to project", which would read as the whole take.
 */
function shortCopy(shortfalls: readonly TakeShortfall[]) {
  return {
    heading: SHORT_HEADING,
    statusLine: "Everything the host received is saved to the project",
    body: `${shortfalls.map(shortfallSentence).join(" ")} Let the host know. You can close this tab.`,
    glyph: "triangle-alert" as const,
  };
}

export type RecordRecoveryViewProps = {
  bootstrap: RecordRecoveryBootstrap;
  token: string;
  uploadOptions?: UseRecoveryUploadOptions;
};

/**
 * Dedicated upload-only `/rec/<recovery-token>` surface. Never opens a live
 * room WebSocket, never requests microphone access, and never shows JoinSheet.
 */
export function RecordRecoveryView({
  bootstrap,
  token,
  uploadOptions,
}: RecordRecoveryViewProps) {
  const recovery = useRecoveryUpload(bootstrap, token, uploadOptions);
  const {
    phase,
    shortfalls,
    sentBytes,
    totalBytes,
    etaSeconds,
    hasLocalCopy,
    errorDetail,
    downloadBusy,
    downloadError,
    downloadNotice,
    pause,
    resume,
    retry,
    downloadLocalCopy,
  } = recovery;

  const headingId = useId();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const short =
    phase === "saved" && shortfalls.length > 0 ? shortCopy(shortfalls) : null;
  const heading = short?.heading ?? phaseHeading(phase);
  const episodeName = bootstrap.episode.name.trim();

  useDocumentTitle(`${heading} | ${episodeName || "ShareCut Studio"}`);

  useEffect(() => {
    titleRef.current?.focus();
  }, [heading]);

  const showProgress =
    totalBytes > 0 &&
    (phase === "sending" ||
      phase === "verifying" ||
      phase === "paused" ||
      phase === "host-offline");
  const progressPercent =
    totalBytes > 0
      ? Math.min(
          100,
          Math.round((Math.min(sentBytes, totalBytes) / totalBytes) * 100),
        )
      : 0;

  const showPause =
    phase === "sending" ||
    phase === "verifying" ||
    phase === "waiting-connection";
  const showResume = phase === "paused";
  const showRetry =
    phase === "host-offline" ||
    phase === "error" ||
    phase === "different-browser" ||
    phase === "unreadable-storage";
  const showLocalSave =
    hasLocalCopy && phase !== "saved" && phase !== "no-takes";
  const hasPrimaryAction = showPause || showResume || showRetry;
  const statusLine =
    short?.statusLine ??
    statusLineText(phase, sentBytes, totalBytes, etaSeconds);
  const announcement = short?.heading ?? phaseAnnouncementText(phase);

  return (
    <main className="sys-recovery" aria-labelledby={headingId}>
      <section className="sys-recovery-inner">
        <BrandSymbol className="sys-cover-mark" />
        <div className="sys-recovery-body">
          <span className="sys-cover-glyph" aria-hidden="true">
            <SystemIcon name={short?.glyph ?? phaseGlyph(phase)} size={48} />
          </span>
          {episodeName ? (
            <p className="sys-recovery-episode">{episodeName}</p>
          ) : null}
          {phase === "link-ended" && hasLocalCopy ? (
            <p className="sys-recovery-eyebrow">Recordings to send</p>
          ) : null}
          <h1
            id={headingId}
            ref={titleRef}
            tabIndex={-1}
            className="sys-cover-title"
          >
            {heading}
          </h1>
          <div className="sys-recovery-status-card">
            <p className="sys-recovery-status" data-phase={phase}>
              {statusLine}
            </p>
            {showProgress ? (
              <progress
                className="sys-recovery-progress"
                max={100}
                value={progressPercent}
                aria-label="Recording upload progress"
              />
            ) : null}
          </div>
          <p className="sys-cover-text">
            {short?.body ?? phaseBody(phase, hasLocalCopy, errorDetail)}
          </p>
          {downloadError ? (
            <p className="sys-recovery-feedback sys-tone-danger" role="alert">
              {downloadError}
            </p>
          ) : downloadNotice ? (
            <p className="sys-recovery-feedback" role="status">
              {downloadNotice}
            </p>
          ) : null}
        </div>
        {hasPrimaryAction || showLocalSave ? (
          <div className="sys-recovery-actions">
            {showPause ? (
              <Button variant="default" onClick={pause}>
                Pause
              </Button>
            ) : null}
            {showResume ? (
              <Button variant="primary" onClick={resume}>
                Resume
              </Button>
            ) : null}
            {showRetry ? (
              <Button variant="primary" onClick={retry}>
                Retry
              </Button>
            ) : null}
            {showLocalSave ? (
              <Button
                variant={hasPrimaryAction ? "link" : "primary"}
                onClick={downloadLocalCopy}
                disabledReason={
                  downloadBusy ? "Preparing local copy" : undefined
                }
              >
                {downloadBusy ? "Preparing local copy…" : "Save a local copy"}
              </Button>
            ) : null}
          </div>
        ) : null}
        <p className="sr-only" aria-live="polite" role="status">
          {announcement}
        </p>
      </section>
    </main>
  );
}
