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
 * The listen link: a Viewer link frozen on the version current when first copied. A ready row
 * until it is made; the first Copy makes it. Shared by the Invite sheet and
 * Deliver, which embeds it in place and also shows the not-set-up note under it.
 */
export function ListenLinkRow({
  options,
  highlight = false,
  share = false,
  compact = false,
  showWarning = false,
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
  /** Stops the link and supplies the heading that will receive focus. */
  onStop?: (token: string) => void;
}) {
  const { listen } = shareRowsOf(options.rows);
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
    />
  ) : (
    <ReadyListenRow
      options={options}
      highlight={highlight}
      share={share}
      compact={compact}
    />
  );
  if (!showWarning) return row;
  const warning = listen ? shownLinkWarning(options, listen.token) : null;
  return (
    <div className="share-link-group">
      {row}
      <div className="share-link-feedback" aria-live="polite">
        {warning?.code === "online_sharing_not_set_up" ? (
          <ShareWarningNote warning={warning} />
        ) : null}
      </div>
    </div>
  );
}

function ReadyListenRow({
  options,
  highlight,
  share,
  compact,
}: {
  options: ShareOptions;
  highlight: boolean;
  share: boolean;
  compact: boolean;
}) {
  const noMix = needsMixFor(options, { listen: true });
  return (
    <LinkRow
      access="viewer"
      link={null}
      linkName="listen link"
      note="Pinned to the version current when you copy it"
      pin={{ pressed: true, disabledReason: LISTEN_PIN_REASON }}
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
