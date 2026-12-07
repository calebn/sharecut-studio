import { useId, useRef, useState } from "react";
import type { HostCause } from "../state/hostReach";
import { STORAGE_LIGHT, type StorageCause } from "../state/storageHealth";
import { SavePopover } from "./SavePopover";
import { SystemIcon } from "./SystemIcon";

type SaveIndicatorBase = {
  cause?: HostCause;
  storageCause?: StorageCause;
  failure?: "unreadable" | "project-unavailable" | "unknown";
  reason?: string;
  justSaved?: boolean;
  waiting?: number;
  kept?: boolean;
  savedAt?: number;
  savedAtMs?: number;
  compact?: boolean;
  action?: { kind: "retry" | "attention"; run: () => void };
  onDownload?: (signal: AbortSignal) => void | Promise<void>;
};

export type SaveIndicatorProps = SaveIndicatorBase &
  (
    | { state: "offline" | "waiting"; waiting: number }
    | {
        state:
          | "saved"
          | "saving"
          | "unreachable"
          | "unkept"
          | "away"
          | "failed";
      }
  );

export const SAVED_COPY_TEXT =
  "Showing a saved copy because the host can't be reached. It is read-only.";

const KEPT_SENTENCE = "Your change is kept. Retry sends it again.";

function savedCopyName(savedAt: number | undefined): string {
  const date = new Date(savedAt ?? NaN);
  return savedAt !== undefined && savedAt > 0 && Number.isFinite(date.getTime())
    ? `Saved copy from ${new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date)}`
    : "Saved copy";
}

function awayLabel(cause: HostCause): string {
  return cause === "device" ? "You're offline" : "Can't reach the host";
}

function withWaiting(label: string, waiting: number | undefined): string {
  return waiting ? `${label}, ${waiting} waiting to send` : label;
}

function nameOf(props: SaveIndicatorProps): string {
  switch (props.state) {
    case "saved":
      return "Saved";
    case "saving":
      return "Saving";
    case "offline":
    case "waiting":
      return withWaiting("Not saved yet", props.waiting);
    case "away":
      return withWaiting(awayLabel(props.cause ?? "host"), props.waiting);
    case "unreachable":
      return withWaiting(savedCopyName(props.savedAt), props.waiting);
    case "unkept":
      return STORAGE_LIGHT;
    case "failed":
      return props.failure === "project-unavailable"
        ? "Project can't be saved"
        : "Save failed";
  }
}

function spokenOf(props: SaveIndicatorProps, name: string): string | null {
  switch (props.state) {
    case "unkept":
      return null;
    case "away":
      return `${name}. This page keeps trying.`;
    case "unreachable":
      return `${name}. ${SAVED_COPY_TEXT}`;
    case "failed":
      return props.kept ? `${name}. ${KEPT_SENTENCE}` : name;
    default:
      return name;
  }
}

function Glyph({ state }: { state: SaveIndicatorProps["state"] }) {
  switch (state) {
    case "saved":
      return <SystemIcon name="check" size={12} />;
    case "saving":
      return <SystemIcon name="progress-ring" size={12} progress={0.3} />;
    case "unreachable":
      return <SystemIcon name="cloud" size={16} className="sys-tone-warning" />;
    case "failed":
      return (
        <SystemIcon
          name="octagon-alert"
          size={16}
          className="sys-tone-danger"
        />
      );
    default:
      return (
        <SystemIcon name="cloud-off" size={16} className="sys-tone-warning" />
      );
  }
}

function Words({ props, name }: { props: SaveIndicatorProps; name: string }) {
  const { state, waiting } = props;
  const count = waiting ? (
    <span aria-hidden="true" className="sys-save-count">
      {waiting}
    </span>
  ) : null;
  if (state === "offline" || state === "waiting") {
    const text = `${waiting} waiting${state === "waiting" ? " to send" : ""}`;
    return (
      <>
        <span className="sys-save-text">{text}</span>
        {count}
      </>
    );
  }
  if (state === "away" || state === "unreachable") {
    const label =
      state === "away"
        ? awayLabel(props.cause ?? "host")
        : savedCopyName(props.savedAt);
    return (
      <>
        {state === "unreachable" ? (
          <span className="sys-save-short" aria-hidden="true">
            Saved copy
          </span>
        ) : null}
        <span className="sys-save-text">
          {waiting ? `${label} · ${waiting} waiting to send` : label}
        </span>
        {count}
      </>
    );
  }
  if (state === "unkept") {
    return (
      <>
        <span className="sys-save-short" aria-hidden="true">
          Not kept
        </span>
        <span className="sys-save-text">{name}</span>
      </>
    );
  }
  if (state === "failed") return <span className="sys-save-text">{name}</span>;
  return null;
}

export function SaveIndicator(props: SaveIndicatorProps) {
  const { state, justSaved, compact } = props;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const name = nameOf(props);
  const spoken = spokenOf(props, name);
  const modifier = state === "waiting" ? "offline" : state;
  const classes = [
    "sys-save",
    `sys-save--${modifier}`,
    justSaved && state === "saved" ? "sys-save--just" : "",
    compact ? "sys-save--compact" : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={classes}>
      <button
        ref={triggerRef}
        type="button"
        className="sys-save-btn"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label={name}
        title={name}
        onClick={() => {
          if (!open) triggerRef.current?.focus({ preventScroll: true });
          setOpen(!open);
        }}
      >
        <Glyph state={state} />
        <Words props={props} name={name} />
      </button>
      <span className="sr-only" role="status">
        {spoken ?? ""}
      </span>
      <SavePopover
        {...props}
        open={open}
        onClose={() => setOpen(false)}
        triggerRef={triggerRef}
        panelId={panelId}
      />
    </span>
  );
}
