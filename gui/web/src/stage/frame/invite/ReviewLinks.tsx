import { useState } from "react";
import { formatListenExportTime } from "../../../stages/deliver/outputLogic";
import {
  reachOf,
  reviewMeta,
  roleLabel,
  roleOf,
  type ShareChoices,
  type ShareOptions,
  shareCopyKey,
  shareRowsOf,
} from "../../../stages/deliver/shareLogic";
import { type LinkMoreItem, LinkRow } from "../../../system/LinkRow";
import { type HostShareRow, REVIEW_ROLES } from "../../../types/shares";
import { BUSY_REASON } from "../../../ui/disabledReason";
import { copyReasonOf, needsMixFor, SET_AT_MAKING } from "./inviteLogic";
import { ShareQrDialog } from "./ShareQrDialog";

type StopProps = {
  options: ShareOptions;
  /** Stops one link at once; the toast the flow raises carries the Undo. */
  onStop: (token: string) => void;
};

/** One link that is made: its role, address, who opened it, Copy and More. */
export function MadeLinkRow({
  row,
  options,
  onStop,
  highlight = false,
  share = false,
  compact = false,
  pinnedReason,
  linkName,
  canUpdateListen = false,
  listenNote,
}: StopProps & {
  row: HostShareRow;
  highlight?: boolean;
  share?: boolean;
  compact?: boolean;
  pinnedReason?: string;
  /** Names the link for assistive technology; the role by default. */
  linkName?: string;
  canUpdateListen?: boolean;
  listenNote?: string;
}) {
  const { busy, copiedKey, blockedKey, tunnel, onCopy, onLoadQr } = options;
  const [qrOpen, setQrOpen] = useState(false);
  const role = roleLabel(row);
  const key = shareCopyKey("link", row.token);
  const busyReason = busy ? BUSY_REASON : undefined;
  const trackedNote =
    listenNote ??
    (row.review_version_label
      ? `Plays the ${formatListenExportTime(row.review_version_label)} export`
      : reviewMeta(row));
  const note = [
    row.minted_by ? "Made by your assistant, with its limits" : "",
    row.tracked ? trackedNote : reviewMeta(row),
  ]
    .filter(Boolean)
    .join(" · ");
  const pausingThis = options.pausingToken === row.token;
  const more: LinkMoreItem[] = [
    ...(onLoadQr
      ? [
          {
            id: "qr",
            label: "Show QR code",
            description:
              "Check reachability and show a scannable HTTPS QR code",
            disabledReason:
              busyReason ??
              (row.url ? undefined : "This link has no address to scan yet."),
            onSelect: () => setQrOpen(true),
          },
        ]
      : []),
    ...(!row.tracked && row.follow_latest === true && options.onPause
      ? [
          {
            id: "pause",
            label: row.paused ? "Resume sharing" : "Pause sharing",
            checked: Boolean(row.paused),
            disabledReason:
              busyReason ?? (pausingThis ? "Updating link…" : undefined),
            onSelect: () => options.onPause?.(row.token, !row.paused),
          },
        ]
      : []),
    row.mcp_url
      ? {
          id: "mcp",
          label:
            copiedKey === shareCopyKey("mcp", row.token)
              ? "Copied assistant link"
              : "Copy assistant link",
          title: "MCP URL",
          description: "MCP URL for an AI assistant",
          disabledReason: busyReason,
          onSelect: () =>
            onCopy("mcp", row.token, "Assistant link", row.mcp_url ?? null),
        }
      : {
          id: "mcp",
          label: "Allow AI assistants",
          title: "MCP URL",
          checked: false,
          disabledReason: SET_AT_MAKING,
          onSelect: () => undefined,
        },
    {
      id: "stop",
      label: "Stop sharing",
      disabledReason: busyReason,
      onSelect: () => onStop(row.token),
    },
  ];
  const linkRow = (
    <LinkRow
      access={roleOf(row)}
      link={row.url}
      linkName={linkName ?? `${role} link`}
      placeholder="This link has no address to copy yet."
      copyState={
        copiedKey === key ? "copied" : blockedKey === key ? "blocked" : "idle"
      }
      reach={row.url ? reachOf(tunnel, row.url) : undefined}
      note={note}
      pin={
        row.tracked
          ? undefined
          : {
              pressed: row.follow_latest === false,
              disabledReason: pinnedReason ?? SET_AT_MAKING,
            }
      }
      extraAction={
        row.tracked && row.older && canUpdateListen && options.onUpdateListen
          ? {
              label: "Update link",
              ariaLabel: "Update link to the latest export",
              busy: options.listenAction === "updating",
              busyLabel: "Updating link…",
              disabledReason: busyReason,
              onClick: () => options.onUpdateListen?.(row.token),
            }
          : undefined
      }
      more={more}
      highlight={highlight}
      share={share}
      compact={compact}
      disabledReason={
        busyReason ??
        (row.url ? undefined : "This link has no address to copy yet.")
      }
      onCopy={() =>
        (share && options.onShare ? options.onShare : onCopy)(
          "link",
          row.token,
          "Link",
          row.url,
        )
      }
    />
  );
  return onLoadQr ? (
    <>
      {linkRow}
      <ShareQrDialog
        open={qrOpen}
        onClose={() => setQrOpen(false)}
        token={row.token}
        roleLabel={role}
        fallbackUrl={row.url}
        onLoadQr={onLoadQr}
        onCopy={(url) => onCopy("link", row.token, "Link", url)}
      />
    </>
  ) : (
    linkRow
  );
}

/** The review links that exist, then a ready row for the next one: Commenter, following the latest, made on first Copy. */
export function ReviewLinks({
  labelledBy,
  ...props
}: StopProps & { labelledBy: string }) {
  const { options } = props;
  const { rows, choices, onChoices, onCreate, onRefreshMix } = options;
  const { review } = shareRowsOf(rows);
  const noMix = needsMixFor(options, { listen: false, choices });
  const busyReason = options.busy ? BUSY_REASON : undefined;
  return (
    <ul className="inv-list" aria-labelledby={labelledBy}>
      {review.map((row) => (
        <li key={row.token} className="inv-item">
          <MadeLinkRow {...props} row={row} />
        </li>
      ))}
      <li className="inv-item">
        <LinkRow
          access={choices.role}
          link={null}
          linkName={`new ${roleLabelOf(choices.role)} link`}
          onRole={(role) => onChoices({ ...choices, role })}
          note={
            choices.freeze
              ? "Pinned to this version"
              : "Follows the latest version"
          }
          pin={{
            pressed: choices.freeze,
            disabledReason: busyReason,
            onChange: (freeze) => onChoices({ ...choices, freeze }),
          }}
          more={[
            {
              id: "mcp",
              label: "Allow AI assistants",
              title: "Mints an MCP URL for AI assistants",
              description: "MCP URL for an AI assistant",
              checked: choices.withMcp,
              disabledReason: busyReason,
              onSelect: () =>
                onChoices({ ...choices, withMcp: !choices.withMcp }),
            },
          ]}
          noMix={noMix ? { onRefresh: onRefreshMix } : undefined}
          making={options.creatingReview}
          disabledReason={copyReasonOf(options)}
          onCopy={() => onCreate()}
        />
      </li>
    </ul>
  );
}

function roleLabelOf(role: ShareChoices["role"]): string {
  return REVIEW_ROLES.find((r) => r.id === role)?.label ?? "Review";
}
