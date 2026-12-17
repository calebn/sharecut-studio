import type { ExportCurrencyKind } from "../../../api";
import {
  LISTEN_CHOICES,
  type ShareOptions,
  shareRowsOf,
  shownLinkWarning,
} from "../../../stages/deliver/shareLogic";
import { LinkRow } from "../../../system/LinkRow";
import { copyReasonOf, needsMixFor } from "./inviteLogic";
import { MadeLinkRow } from "./ReviewLinks";
import { ShareWarningNote } from "./ShareWarningNote";

export const LISTEN_PIN_REASON =
  "The listen link is pinned to the version current when you copy it.";

/**
 * The listen link: a Viewer link frozen on the exported version. Shared by the Invite sheet
 * and Deliver (`variant="deliver"`), which embeds it in place with Make link / Update link
 * and a polite Listen link status region.
 */
export function ListenLinkRow({
  options,
  highlight = false,
  share = false,
  compact = false,
  showWarning = false,
  variant = "invite",
  exportCurrency = null,
  onStop = options.onStop,
}: {
  options: ShareOptions;
  /** Outlines Copy as the follow-up to an export. */
  highlight?: boolean;
  /** Phone: opens the system share sheet (`Share`) with fallback to Copy / manual selection. */
  share?: boolean;
  compact?: boolean;
  /** Deliver: show the not-set-up note about this link under the row, in its own polite region. */
  showWarning?: boolean;
  variant?: "invite" | "deliver";
  exportCurrency?: ExportCurrencyKind | null;
  /** Stops the link and supplies the heading that will receive focus. */
  onStop?: (token: string) => void;
}) {
  const { listen } = shareRowsOf(options.rows);
  const canExportGate =
    variant === "deliver" &&
    exportCurrency !== null &&
    exportCurrency !== "current";
  const staleExportNeedsRedo =
    exportCurrency === "edited" || exportCurrency === "needs_redoing";
  const listenNote =
    listen && variant === "deliver" && staleExportNeedsRedo && !listen.older
      ? "This link plays the latest export. Export again, then update the link."
      : undefined;
  const row = listen ? (
    <MadeLinkRow
      row={listen}
      options={options}
      onStop={onStop}
      highlight={highlight}
      share={share}
      compact={compact}
      pinnedReason={LISTEN_PIN_REASON}
      linkName="listen link"
      canUpdateListen={exportCurrency === null || exportCurrency === "current"}
      listenNote={listenNote}
    />
  ) : canExportGate ? (
    <p className="dv-note">
      {staleExportNeedsRedo
        ? "A listen link plays the exported episode. Export again first."
        : "A listen link plays the exported episode. Export first."}
    </p>
  ) : (
    <ReadyListenRow
      options={options}
      highlight={highlight}
      share={share}
      compact={compact}
      variant={variant}
    />
  );
  if (!showWarning) return row;
  const warning = listen ? shownLinkWarning(options, listen.token) : null;
  const busyFeedback =
    options.listenAction === "making"
      ? "Making link…"
      : options.listenAction === "updating"
        ? "Updating link…"
        : null;
  return (
    <div className="share-link-group">
      {row}
      <div
        className="share-link-feedback"
        role="status"
        aria-live="polite"
        aria-label="Listen link status"
      >
        {busyFeedback ??
          (warning?.code === "online_sharing_not_set_up" ? (
            <ShareWarningNote warning={warning} />
          ) : variant === "deliver" && options.error ? (
            options.error
          ) : null)}
      </div>
    </div>
  );
}

function ReadyListenRow({
  options,
  highlight,
  share,
  compact,
  variant,
}: {
  options: ShareOptions;
  highlight: boolean;
  share: boolean;
  compact: boolean;
  variant: "invite" | "deliver";
}) {
  const noMix = needsMixFor(options, { listen: true });
  const deliver = variant === "deliver";
  return (
    <LinkRow
      access="viewer"
      link={null}
      linkName={deliver ? "the episode" : "listen link"}
      note={
        deliver ? undefined : "Pinned to the version current when you copy it"
      }
      placeholder={deliver ? "Not shared yet" : undefined}
      primaryLabel={deliver ? (share ? "Share link" : "Make link") : undefined}
      primaryAriaLabel={
        deliver
          ? share
            ? "Share link to the episode"
            : "Make link to the episode"
          : undefined
      }
      making={options.listenAction === "making"}
      busyLabel="Making link…"
      pin={
        deliver
          ? undefined
          : { pressed: true, disabledReason: LISTEN_PIN_REASON }
      }
      noMix={noMix ? { onRefresh: options.onRefreshMix } : undefined}
      highlight={highlight}
      share={share}
      compact={compact}
      disabledReason={copyReasonOf(options)}
      onCopy={() =>
        share
          ? options.onCreate(LISTEN_CHOICES, { viaShare: true })
          : options.onCreate(LISTEN_CHOICES)
      }
    />
  );
}
