import { useEffect, useId, useRef, useState } from "react";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import { VideoCopies } from "../panels/VideoCopies";
import type { SystemIconName } from "../system/icons";
import { SystemIcon } from "../system/SystemIcon";
import { BrandSymbol, Button } from "../ui";
import { AVAILABLE_AUDIO, confirmationCopy } from "./audioConfirmation";
import { GuestInboxPanel } from "./GuestInboxPanel";
import type { InboxBroker } from "./inbox/broker";
import { inboxBroker as shippedBroker } from "./inbox/brokerSource";
import {
  allStored,
  covers,
  formatMegabytes,
  HELD_ELSEWHERE,
  hostAway,
  rowLabel,
  rowsFor,
  surfaceOf,
  unconfirmedSaved,
} from "./inboxSurface";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import { shortfallSentence, type TakeShortfall } from "./recoveryShortfall";
import {
  type RecoveryPhase,
  type UseRecoveryUploadOptions,
  useRecoveryUpload,
} from "./upload/useRecoveryUpload";
import { type OpenInbox, useGuestInbox } from "./useGuestInbox";
import { type RecoveryVideo, useRecoveryVideo } from "./useRecoveryVideo";

const AUDIO_ONLY = "This page sends audio only. It doesn't send your video.";
const AUDIO_SAVED = "Audio saved to project";
const AUDIO_UNREAD = "Couldn't check this device for unsent audio";
const NO_UNSENT_AUDIO = "We can't verify local audio on this device";

function savedTitle(video: RecoveryVideo): string {
  return video === "none" ? "Saved to project" : AUDIO_SAVED;
}

function closing(text: string, video: RecoveryVideo): string {
  return video === "none" ? `${text} You can close this tab.` : text;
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
  video: RecoveryVideo,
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
      return savedTitle(video);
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
      return video === "held"
        ? NO_UNSENT_AUDIO
        : "We can't verify a recording on this device";
    case "unreadable-storage":
      return video === "held"
        ? AUDIO_UNREAD
        : "Browser storage couldn't be read";
    case "no-takes":
      return "Nothing waiting to send";
    case "link-ended":
      return "Recovery link is no longer active";
    case "error":
      return "Couldn't finish sending";
  }
}

function phaseAnnouncementText(
  phase: RecoveryPhase,
  video: RecoveryVideo,
): string {
  switch (phase) {
    case "waiting-connection":
      return "Waiting for connection";
    case "sending":
      return "Sending recording";
    case "verifying":
      return "Verifying";
    case "saved":
      return savedTitle(video);
    case "paused":
      return "Sending paused";
    case "host-offline":
      return "Waiting for host to come online";
    case "different-browser":
      return video === "held"
        ? NO_UNSENT_AUDIO
        : "We can't verify a recording on this device";
    case "unreadable-storage":
      return video === "held"
        ? AUDIO_UNREAD
        : "Browser storage couldn't be read";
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

function phaseHeading(phase: RecoveryPhase, video: RecoveryVideo): string {
  if (phase === "saved") return savedTitle(video);
  if (phase === "no-takes") return "Nothing to send";
  if (phase === "link-ended") return "This recovery link has ended";
  return "Recordings to send";
}

function phaseBody(
  phase: RecoveryPhase,
  hasLocalCopy: boolean,
  errorDetail: string | null,
  video: RecoveryVideo,
): string {
  switch (phase) {
    case "waiting-connection":
      return "Checking what this device still holds and connecting to the host. Sending runs while this tab stays open.";
    case "sending":
      return "Sending runs while this tab stays open. Closing this tab pauses the transfer.";
    case "verifying":
      return "All parts transferred. Waiting for the host to confirm your file is saved to the project. Keep this tab open.";
    case "saved":
      return video === "none"
        ? "Your full-quality recording is saved to the host's project. You can close this tab."
        : "Your audio is saved to the host's project.";
    case "paused":
      return "Sending is paused. Your recording stays safely on this device until you resume while this tab stays open.";
    case "host-offline":
      return "Your recording is safe on this device. Sending will resume automatically when the host is online while this tab stays open.";
    case "different-browser":
      if (video === "held") {
        return "If you also recorded in another browser or on another device, open this link there to send that audio.";
      }
      return "If you recorded in another browser or profile, open this link in the browser and device you recorded on.";
    case "unreadable-storage":
      if (video === "held") {
        return "If this recording is open in another tab, let that tab finish first. Then retry, or check browser storage permissions.";
      }
      return "We can't verify a recording on this device. Check browser storage permissions, then retry in the browser and device you recorded on.";
    case "no-takes":
      return closing(
        "There are no recorded takes waiting to send for this link.",
        video,
      );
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

/**
 * What the one live region says: the page's own line and each row, whichever
 * changed. Byte counts are never part of a line, so they are never read out.
 */
function useAnnouncement(lines: readonly string[]): string {
  const key = JSON.stringify(lines);
  const [state, setState] = useState({ key, lines, said: lines.join(". ") });
  if (state.key === key) return state.said;
  const fresh = lines.filter((line) => !state.lines.includes(line));
  /* A line that is gone is not left behind to be found, as the card's is. */
  const stale = state.lines.some(
    (line) => !lines.includes(line) && state.said.includes(line),
  );
  const said = fresh.length ? fresh.join(". ") : stale ? "" : state.said;
  setState({ key, lines, said });
  return said;
}

const SHORT_HEADING = "Part of your recording is missing";

/**
 * The saved page when the host holds every file but a take still lacks audio:
 * never "Saved to project", which would read as the whole take.
 */
function shortCopy(shortfalls: readonly TakeShortfall[], video: RecoveryVideo) {
  const sentences = shortfalls.map((shortfall) =>
    shortfall.kind === "not-recorded" && video !== "none"
      ? `Take ${shortfall.take}'s audio wasn't recorded on this device.`
      : shortfallSentence(shortfall),
  );
  const lead = `${sentences.join(" ")} Let the host know.`;
  return {
    heading: SHORT_HEADING,
    statusLine: "Everything the host received is saved to the project",
    lead,
    body: closing(lead, video),
    glyph: "triangle-alert" as const,
  };
}

export type RecordRecoveryViewProps = {
  bootstrap: RecordRecoveryBootstrap;
  token: string;
  uploadOptions?: UseRecoveryUploadOptions;
  /** For tests. No shipped caller passes either, and there is no broker. */
  inboxBroker?: InboxBroker | null;
  openInbox?: OpenInbox;
};

/**
 * Dedicated upload-only `/rec/<recovery-token>` surface. Never opens a live
 * room WebSocket, never requests microphone access, and never shows JoinSheet.
 */
export function RecordRecoveryView({
  bootstrap,
  token,
  uploadOptions,
  inboxBroker = shippedBroker(),
  openInbox,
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
    copyLimits,
    downloadBusy,
    downloadError,
    downloadNotice,
    pause,
    resume,
    retry,
    downloadLocalCopy,
    localSegments,
    openSink,
  } = recovery;
  const { load: loadVideo, video } = useRecoveryVideo(
    bootstrap.session_id,
    bootstrap.participant_id,
  );
  const inbox = useGuestInbox({
    broker: inboxBroker,
    open: openInbox,
    bootstrap,
    phase,
    localSegments,
    openSink,
  });

  const headingId = useId();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const short =
    phase === "saved" && shortfalls.length > 0
      ? shortCopy(shortfalls, video)
      : null;
  const savedLead =
    short?.lead ??
    "Your full-quality recording is saved to the host's project.";
  /* Until the client can answer for a file, the page claims nothing of it. */
  const unanswered =
    inbox.kind === "pending" && phase === "saved" && localSegments.length > 0;
  const surface =
    inbox.kind === "on" && !copyLimits
      ? surfaceOf({
          phase,
          hold: inbox.hold,
          snapshot: inbox.snapshot,
          localSegments,
          savedLead,
        })
      : unanswered
        ? unconfirmedSaved(savedLead)
        : null;
  const away = inbox.kind === "on" && hostAway(phase, inbox.hold);
  const rows = inbox.kind === "on" ? rowsFor(phase, inbox.snapshot.items) : [];
  const prompt =
    inbox.kind === "on" &&
    away &&
    hasLocalCopy &&
    (!copyLimits || copyLimits.available)
      ? inbox.snapshot.needsAcceptance
      : null;
  const consent =
    inbox.kind === "on" && prompt
      ? {
          linkKey: prompt.linkKey,
          keysChanged: prompt.keysChanged,
          disclosure: inbox.disclosure.text,
          allSent: !copyLimits && allStored(inbox.snapshot, localSegments),
        }
      : null;
  const held =
    inbox.kind === "on" &&
    away &&
    inbox.snapshot.heldElsewhere &&
    !covers(inbox.snapshot.items, localSegments);
  const heading =
    short?.heading ?? surface?.heading ?? phaseHeading(phase, video);
  const episodeName = bootstrap.episode.name.trim();

  useDocumentTitle(`${heading} | ${episodeName || "ShareCut Studio"}`);

  useEffect(() => {
    titleRef.current?.focus();
  }, [heading]);

  /* With the host away the inbox's rows carry the bytes; these are stale. */
  const showProgress =
    totalBytes > 0 &&
    !(surface && away) &&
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
    surface?.showPause ||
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
    (hasLocalCopy &&
      !copyLimits &&
      phase !== "saved" &&
      phase !== "no-takes") ||
    !!copyLimits?.available;
  const hasPrimaryAction = showPause || showResume || showRetry;
  const statusLine =
    phase === "host-offline" && !hasLocalCopy && !surface
      ? "We can't verify a recording on this device"
      : copyLimits?.waiting && phase === "error" && !errorDetail
        ? "Waiting for room confirmation"
        : (short?.statusLine ??
          surface?.statusLine ??
          statusLineText(phase, sentBytes, totalBytes, etaSeconds, video));
  const announcement = useAnnouncement([
    copyLimits?.waiting && phase === "error" && !errorDetail
      ? statusLine
      : (short?.heading ??
        surface?.statusLine ??
        phaseAnnouncementText(phase, video)),
    ...rows.map((row) => `${rowLabel(row, rows)}: ${row.receipt.text}`),
    ...(consent ? ["You can send without waiting for the host."] : []),
    ...(held ? [HELD_ELSEWHERE] : []),
    ...(video === "held" ? [AUDIO_ONLY] : []),
  ]);
  const onRetry = () => {
    retry();
    if (inbox.kind === "on") void inbox.tryNow().catch(() => undefined);
  };
  const onResume = () => {
    resume();
    if (inbox.kind === "on") void inbox.tryNow().catch(() => undefined);
  };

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
            {phase === "host-offline" && !hasLocalCopy && !surface
              ? "Try again in the original browser and profile when the host is online."
              : copyLimits && phase === "link-ended"
                ? "Ask the host for a fresh recovery link."
                : copyLimits?.waiting && phase === "error" && !errorDetail
                  ? "Keep this browser’s data so your recording can be checked."
                  : (surface?.body ??
                    short?.body ??
                    phaseBody(phase, hasLocalCopy, errorDetail, video))}
          </p>
          {copyLimits ? (
            <p className="sys-recovery-feedback" role="status">
              {confirmationCopy(copyLimits)}
            </p>
          ) : null}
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
        {inbox.kind === "on" ? (
          <GuestInboxPanel
            consent={consent}
            rows={rows}
            held={held}
            onAccept={inbox.accept}
            onSendAgain={inbox.sendAgain}
          />
        ) : null}
        {hasPrimaryAction || showLocalSave ? (
          <div className="sys-recovery-actions">
            {showPause ? (
              <Button variant="default" onClick={pause}>
                Pause
              </Button>
            ) : null}
            {showResume ? (
              <Button variant="primary" onClick={onResume}>
                Resume
              </Button>
            ) : null}
            {showRetry ? (
              <Button
                variant={consent ? "default" : "primary"}
                onClick={onRetry}
              >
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
                {downloadBusy
                  ? "Preparing local copy…"
                  : copyLimits
                    ? AVAILABLE_AUDIO
                    : "Save a local copy"}
              </Button>
            ) : null}
          </div>
        ) : null}
        {video === "held" ? (
          <p className="sys-cover-text">{AUDIO_ONLY}</p>
        ) : null}
        <VideoCopies load={loadVideo} version="" place="cover" />
        <p className="sr-only" aria-live="polite" role="status">
          {announcement}
        </p>
      </section>
    </main>
  );
}
