import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { useCoarsePrimaryPointer } from "../hooks/useSystemShareUrl";
import { Avatar, Button } from "../ui";
import { unavailableReason, useDisabledReasonNote } from "../ui/disabledReason";
import { Menu, MenuItem } from "../ui/Menu";
import { tip, tipUnless } from "../ui/tip";
import type { LinkRole } from "./linkRoles";
import { middleTruncate } from "./linkText";
import { type LinkReach, ReachGlyph } from "./ReachGlyph";
import { RoleChip } from "./RoleChip";
import { SystemIcon } from "./SystemIcon";
import { chordLabel, iconOf } from "./verbDisplay";

export type LinkCopyState = "idle" | "copied" | "blocked";

/** One choice in a Link row's More menu. */
export type LinkMoreItem = {
  id: string;
  label: string;
  onSelect: () => void;
  /** A setting the item turns on or off, such as Allow AI assistants. */
  checked?: boolean;
  disabledReason?: string;
  /** Secondary text shown under the label (e.g., technical detail such as MCP URL). */
  description?: string;
  /** Tooltip / technical context when the primary label avoids jargon. */
  title?: string;
  ariaDescription?: string;
};

export type LinkRowProps = {
  access: LinkRole;
  /** Null until the first Copy mints it. */
  link: string | null;
  openedBy?: readonly { name: string; colorIndex?: number }[];
  copyState?: LinkCopyState;
  /** Phone: offers the system share sheet (Share) with fallback to Copy / manual selection. */
  share?: boolean;
  /** No mix exists: the row offers Refresh mix instead of a link. */
  noMix?: { onRefresh: () => void };
  /** Highlights Copy as the follow-up to an export. */
  highlight?: boolean;
  /** A line of its own above the note, never cut, such as who made the link. */
  mark?: string;
  /** One short note, such as "Pinned to Rough cut". */
  note?: ReactNode;
  compact?: boolean;
  /** Online sharing: a globe glyph with a popover. Shown only once there is a link. */
  reach?: LinkReach;
  /** Lets the person pick the role while the link is not made yet. */
  onRole?: (role: LinkRole) => void;
  /** The pin toggle: frozen on this version (on) or following the latest (off). Without `onChange` it only shows the state. */
  pin?: {
    pressed: boolean;
    onChange?: (next: boolean) => void;
    disabledReason?: string;
  };
  /** How many people opened it; defaults to the avatars given. */
  openedCount?: number;
  /** The More menu: QR code, Allow AI assistants, Replace link, Stop sharing. Without items there is no button. */
  more?: readonly LinkMoreItem[];
  /** Names the link for assistive technology when a page has several rows: "Copy Commenter link". */
  linkName?: string;
  disabledReason?: string;
  making?: boolean;
  /** Shown while there is no link; the default says the first Copy makes it. */
  placeholder?: string;
  /** Override the primary button's visible label (e.g. "Make link") & busy copy ("Making link…"). */
  primaryLabel?: string;
  primaryAriaLabel?: string;
  busyLabel?: string;
  /** Optional secondary action before More (e.g. Update link on an older Listen link). */
  extraAction?: {
    label: string;
    ariaLabel: string;
    busy?: boolean;
    busyLabel?: string;
    disabledReason?: string;
    onClick: () => void;
  };
  onCopy: () => void;
};

export function LinkRow({
  access,
  link,
  openedBy = [],
  copyState = "idle",
  share = false,
  noMix,
  highlight = false,
  mark,
  note,
  compact = false,
  reach,
  onRole,
  pin,
  openedCount,
  more = [],
  linkName,
  disabledReason,
  making = false,
  placeholder = "Made when you copy it",
  primaryLabel,
  primaryAriaLabel,
  busyLabel = "Making link…",
  extraAction,
  onCopy,
}: LinkRowProps) {
  const [moreOpen, setMoreOpen] = useState(false);
  const coarsePrimary = useCoarsePrimaryPointer();
  const textRef = useRef<HTMLSpanElement>(null);
  const blocked = copyState === "blocked";
  useEffect(() => {
    if (!blocked) return;
    const text = textRef.current;
    const selection = window.getSelection?.();
    if (text && selection) selection.selectAllChildren(text);
  }, [blocked]);
  const pinReason = unavailableReason(
    pin?.disabledReason ??
      (pin && !pin.onChange ? "Pinning is not available here." : undefined),
  );
  const pinNote = useDisabledReasonNote(
    pinReason,
    "sys-link-note sys-link-note--reason",
  );
  if (noMix) {
    return (
      <div className="sys-link" data-state="no-mix">
        <span className="sys-link-text" data-placeholder="true">
          Make a mix to share
        </span>
        <Button onClick={noMix.onRefresh}>Refresh mix</Button>
      </div>
    );
  }
  const people = openedCount ?? openedBy.length;
  const makingNow = making && copyState === "idle";
  const blockedLabel =
    share || coarsePrimary
      ? "Select the link, then copy"
      : `Press ${chordLabel({ key: "C", mod: true })}`;
  const idleLabel = primaryLabel ?? (share ? "Share" : "Copy");
  const label =
    copyState === "copied"
      ? "Copied"
      : copyState === "blocked"
        ? blockedLabel
        : makingNow
          ? busyLabel
          : idleLabel;
  const buttonAriaLabel =
    copyState === "idle" && !makingNow && primaryAriaLabel
      ? primaryAriaLabel
      : makingNow && primaryLabel
        ? busyLabel
        : linkName
          ? `${label} ${linkName}`
          : undefined;
  return (
    <div
      className="sys-link"
      data-copy={copyState}
      data-made={link ? "true" : undefined}
      data-highlight={highlight ? "true" : undefined}
    >
      <div className="sys-link-main">
        <RoleChip
          access={access}
          compact={compact}
          onChange={link ? undefined : onRole}
          disabledReason={link ? undefined : disabledReason}
        />
        <span
          className="sys-link-text sys-mono"
          data-placeholder={link ? undefined : "true"}
          data-selected={copyState === "blocked" || undefined}
          ref={textRef}
          tabIndex={blocked ? 0 : undefined}
          {...tipUnless(
            link,
            link && copyState !== "blocked" ? middleTruncate(link) : link,
          )}
        >
          {link
            ? copyState === "blocked"
              ? link
              : middleTruncate(link)
            : placeholder}
        </span>
      </div>
      {mark ? <span className="sys-link-mark">{mark}</span> : null}
      {note ? (
        <span
          className="sys-link-note"
          {...tip({
            text: typeof note === "string" ? note : undefined,
            drawnOnly: true,
          })}
        >
          {note}
        </span>
      ) : null}
      {pinNote.note}
      <div className="sys-link-side">
        {link && reach ? <ReachGlyph reach={reach} /> : null}
        {openedBy.length > 0 ? (
          <span
            className="sys-link-opened"
            role="img"
            aria-label={`Opened by ${openedBy.map((p) => p.name).join(", ")}`}
          >
            {openedBy.slice(0, 3).map((p) => (
              <Avatar
                key={p.name}
                name={p.name}
                colorIndex={p.colorIndex}
                size="sm"
              />
            ))}
          </span>
        ) : null}
        {people > 0 ? (
          <span
            className="sys-link-count"
            data-testid="link-opened-count"
            {...(openedBy.length > 0
              ? { "aria-hidden": true }
              : {
                  role: "img",
                  "aria-label": `Opened by ${people} ${people === 1 ? "person" : "people"}`,
                })}
          >
            {people}
          </span>
        ) : null}
        {pin ? (
          <button
            type="button"
            className="sys-icon-btn"
            aria-pressed={pin.pressed}
            aria-label="Pin to this version"
            aria-disabled={pinReason !== undefined || undefined}
            onClick={() => {
              if (pinReason === undefined) pin.onChange?.(!pin.pressed);
            }}
            {...tip(pinReason ?? "Pin to this version", pinNote.describedBy)}
          >
            <SystemIcon name="pin" size={14} />
          </button>
        ) : null}
        <Button
          variant="default"
          disabledReason={makingNow ? undefined : disabledReason}
          aria-label={buttonAriaLabel}
          aria-disabled={makingNow || undefined}
          aria-busy={makingNow || undefined}
          onClick={makingNow ? undefined : onCopy}
          aria-live="polite"
        >
          <SystemIcon name={iconOf("copyLink")} size={14} />
          {label}
        </Button>
        {extraAction ? (
          <Button
            variant="default"
            disabledReason={
              extraAction.busy ? undefined : extraAction.disabledReason
            }
            aria-label={
              extraAction.busy
                ? (extraAction.busyLabel ?? extraAction.ariaLabel)
                : extraAction.ariaLabel
            }
            aria-disabled={extraAction.busy || undefined}
            aria-busy={extraAction.busy || undefined}
            onClick={extraAction.busy ? undefined : extraAction.onClick}
          >
            {extraAction.busy
              ? (extraAction.busyLabel ?? extraAction.label)
              : extraAction.label}
          </Button>
        ) : null}
        {more.length > 0 ? (
          <Menu
            open={moreOpen}
            onOpenChange={setMoreOpen}
            label={linkName ? `More for ${linkName}` : "More"}
            trigger={(props) => (
              <Button
                {...props}
                aria-label={linkName ? `More for ${linkName}` : "More"}
                tip="More"
              >
                <SystemIcon name="ellipsis" size={16} />
              </Button>
            )}
          >
            {more.map((item) => (
              <MenuItem
                key={item.id}
                checked={item.checked}
                disabledReason={item.disabledReason}
                tip={item.title}
                description={item.description}
                ariaDescription={item.ariaDescription}
                onSelect={() => {
                  setMoreOpen(false);
                  item.onSelect();
                }}
              >
                {item.label}
              </MenuItem>
            ))}
          </Menu>
        ) : null}
      </div>
    </div>
  );
}
