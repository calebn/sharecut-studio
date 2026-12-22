import { type KeyboardEvent, type ReactNode, useId, useState } from "react";
import { Button } from "../ui";
import { useDisabledReasonNote } from "../ui/disabledReason";
import type { SystemIconName } from "./icons";
import { clampUnit, percentOf } from "./progress";
import { StatusGlyph } from "./StatusGlyph";
import { SystemIcon } from "./SystemIcon";
import { STATUS_ROW_GLYPH, type StatusRowState } from "./statusText";

export type { StatusRowState };

type StatusRowBase = {
  state: StatusRowState;
  title: string;
  /** Numbers and plain detail: "3 of 5 sources". */
  detail?: string;
  /** 0 to 1 (held to that range), shown as a 4 px bar while running. */
  progress?: number;
  /** Words for the bar when `detail` is not a sentence of its own ("62 percent"). */
  valueText?: string;
  /** The bar's accessible name when the title alone would repeat across rows. */
  barLabel?: string;
  /** `timer` for a title that ticks, so a screen reader does not read each change. */
  titleRole?: "timer";
  /** The main action; `name` is the accessible name when the label alone would repeat. */
  action?: {
    label: string;
    name?: string;
    icon?: SystemIconName;
    onAction: () => void;
    disabledReason?: string;
    /** Draw the action filled, for the one step to take. */
    primary?: boolean;
    tabIndex?: number;
    focusKey?: string;
    focusThen?: string;
  };
  /** A native download link action, rendered as `<a download>` when enabled or disabled `<Button>`. */
  linkAction?: {
    label: string;
    name?: string;
    icon?: SystemIconName;
    href: string;
    download: string;
    disabledReason?: string;
    onClick?: () => void;
  };
  /** A quieter action beside the main one, such as Save a copy next to Resume saving. */
  secondaryAction?: {
    label: string;
    name?: string;
    onAction: () => void;
    disabledReason?: string;
  };
  /** A third action after the main one, for a row the spec gives three verbs (guest conflict: Drop it). */
  tertiaryAction?: { label: string; name?: string; onAction: () => void };
  /** The technical text behind a Details button: a failed row's cause, or the engine's own words for a finished one. */
  details?: string;
  /** `list` 48, `alert` 44, `inline` 32. */
  density?: "list" | "alert" | "inline";
};

export type StatusRowProps = StatusRowBase & {
  /** Child rows make the row expandable. */
  children?: ReactNode;
  expanded?: boolean;
  onToggle?: () => void;
  onOpen?: never;
  current?: never;
  rovingCurrent?: never;
  pill?: never;
  describedBy?: never;
};

export type OpenedBy = "keyboard" | "pointer";

type StatusRowControlProps = StatusRowBase & {
  onOpen: (by: OpenedBy) => void;
  current?: boolean;
  rovingCurrent?: boolean;
  pill?: ReactNode;
  describedBy?: string;
  children?: never;
  expanded?: never;
  onToggle?: never;
};

const isRtl = (el: Element) =>
  el.closest("[dir]")?.getAttribute("dir") === "rtl";

/** One line about a state someone may need to act on, or a task that runs. */
export function StatusRow({
  onOpen,
  current = false,
  rovingCurrent,
  pill,
  describedBy,
  state,
  title,
  detail,
  progress,
  valueText,
  barLabel,
  action,
  linkAction,
  secondaryAction,
  tertiaryAction,
  titleRole,
  details,
  density = "list",
  children,
  expanded = false,
  onToggle,
}: StatusRowProps | StatusRowControlProps) {
  const childrenId = useId();
  const detailsId = useId();
  const reason = useDisabledReasonNote(
    action?.disabledReason ?? linkAction?.disabledReason,
  );
  const [detailsOpen, setDetailsOpen] = useState(false);
  const cause = details?.trim();
  const showDetails = Boolean(cause);
  if (!showDetails && detailsOpen) setDetailsOpen(false);
  const expandable = Boolean(children);
  const text = (
    <>
      <span className="sys-status-title" role={titleRole}>
        {title}
      </span>
      {detail ? <span className="sys-status-detail">{detail}</span> : null}
    </>
  );
  return (
    <div className={`sys-status sys-status--${density}`} data-state={state}>
      <div className="sys-status-line">
        <StatusGlyph
          state={STATUS_ROW_GLYPH[state]}
          progress={progress}
          colon
        />
        {onOpen ? (
          <button
            type="button"
            className="sys-status-text sys-status-toggle"
            data-row-control
            tabIndex={(rovingCurrent ?? current) ? 0 : -1}
            data-roving-current={rovingCurrent ? "true" : undefined}
            aria-current={current ? "true" : undefined}
            aria-describedby={describedBy}
            onClick={(event) =>
              onOpen(event.detail > 0 ? "pointer" : "keyboard")
            }
            onKeyDown={(event: KeyboardEvent<HTMLButtonElement>) => {
              const forward = isRtl(event.currentTarget)
                ? "ArrowLeft"
                : "ArrowRight";
              if (
                event.key !== forward ||
                event.altKey ||
                event.ctrlKey ||
                event.metaKey ||
                event.shiftKey
              )
                return;
              event.preventDefault();
              onOpen("keyboard");
            }}
          >
            {detail ? <span className="sr-only">{title},</span> : null}
            <span
              className="sys-status-title"
              aria-hidden={detail ? true : undefined}
            >
              {title}
            </span>
            {detail ? (
              <>
                {" "}
                <span className="sys-status-detail">{detail}</span>
              </>
            ) : null}
          </button>
        ) : expandable ? (
          <button
            type="button"
            className="sys-status-text sys-status-toggle"
            aria-expanded={expanded}
            aria-controls={expanded ? childrenId : undefined}
            onClick={onToggle}
          >
            {text}
          </button>
        ) : (
          <span className="sys-status-text">{text}</span>
        )}
        {pill ? (
          <span className="sys-status-pill" aria-hidden="true">
            {pill}
          </span>
        ) : null}
        {action ||
        linkAction ||
        secondaryAction ||
        tertiaryAction ||
        showDetails ? (
          <div className="sys-status-actions">
            {showDetails ? (
              <Button
                aria-expanded={detailsOpen}
                aria-controls={detailsOpen ? detailsId : undefined}
                aria-label={`Details for ${title}`}
                onClick={() => setDetailsOpen((open) => !open)}
              >
                Details
              </Button>
            ) : null}
            {secondaryAction ? (
              <Button
                aria-label={secondaryAction.name}
                disabledReason={secondaryAction.disabledReason}
                onClick={secondaryAction.onAction}
              >
                {secondaryAction.label}
              </Button>
            ) : null}
            {action ? (
              <Button
                variant={
                  state === "failed" || action.primary ? "primary" : "default"
                }
                aria-label={action.name}
                disabledReason={action.disabledReason}
                data-focus-key={action.focusKey}
                data-focus-then={action.focusThen}
                data-row-action={action.tabIndex === undefined ? undefined : ""}
                tabIndex={action.tabIndex}
                {...reason.describedBy}
                onClick={action.onAction}
              >
                {action.icon ? (
                  <SystemIcon name={action.icon} size={14} />
                ) : null}
                {action.label}
              </Button>
            ) : null}
            {linkAction ? (
              linkAction.disabledReason ? (
                <Button
                  aria-label={linkAction.name}
                  disabledReason={linkAction.disabledReason}
                  {...reason.describedBy}
                >
                  {linkAction.icon ? (
                    <SystemIcon name={linkAction.icon} size={14} />
                  ) : null}
                  {linkAction.label}
                </Button>
              ) : (
                <a
                  className="ui-control modifier-action"
                  href={linkAction.href}
                  download={linkAction.download}
                  aria-label={linkAction.name}
                  onClick={linkAction.onClick}
                >
                  {linkAction.icon ? (
                    <SystemIcon name={linkAction.icon} size={14} />
                  ) : null}
                  {linkAction.label}
                </a>
              )
            ) : null}
            {tertiaryAction ? (
              <Button
                aria-label={tertiaryAction.name}
                onClick={tertiaryAction.onAction}
              >
                {tertiaryAction.label}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
      {reason.note}
      {showDetails && detailsOpen ? (
        <p id={detailsId} className="sys-status-cause">
          {cause}
        </p>
      ) : null}
      {state === "running" && progress !== undefined ? (
        <div
          className="sys-status-bar"
          role="progressbar"
          aria-label={barLabel ?? title}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percentOf(progress)}
          aria-valuetext={
            valueText ?? (detail || `${percentOf(progress)} percent`)
          }
        >
          <span style={{ inlineSize: `${clampUnit(progress) * 100}%` }} />
        </div>
      ) : null}
      {expandable && expanded ? (
        <div id={childrenId} className="sys-status-children">
          {children}
        </div>
      ) : null}
    </div>
  );
}
