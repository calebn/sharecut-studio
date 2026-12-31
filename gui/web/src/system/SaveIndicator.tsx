import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { type EditHold, HOLD_TEXT } from "../state/editHold";
import type { HostCause } from "../state/hostReach";
import { STORAGE_LIGHT, type StorageCause } from "../state/storageHealth";
import { tipUnless } from "../ui/tip";
import { SavePopover } from "./SavePopover";
import { SystemIcon } from "./SystemIcon";

type SaveIndicatorBase = {
  cause?: HostCause;
  storageCause?: StorageCause;
  failure?: "unreadable" | "project-unavailable" | "unknown";
  reason?: string;
  justSaved?: boolean;
  waiting?: number;
  /** Why the host takes nothing that waits, though it answers. */
  hold?: EditHold;
  kept?: boolean;
  savedAt?: number;
  savedAtMs?: number;
  action?: { kind: "retry" | "attention"; run: () => void };
  onDownload?: (signal: AbortSignal) => void | Promise<void>;
  quietWhenSaved?: boolean;
  returnFocusTo?: () => void;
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
    case "waiting":
      return props.hold ? `${name}. ${HOLD_TEXT[props.hold]}` : name;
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

function wordsSayName({ state, waiting }: SaveIndicatorProps): boolean {
  if (state === "failed" || state === "unkept") return true;
  return (state === "away" || state === "unreachable") && !waiting;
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
  const { state, justSaved, quietWhenSaved, returnFocusTo } = props;
  const rootRef = useRef<HTMLSpanElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const quiet = quietWhenSaved === true && state === "saved" && !open;
  const holdsFocus = useRef(false);
  const focusedAtClose = useRef(false);
  const wasQuiet = useRef(quiet);
  const handBack = useRef(returnFocusTo);
  handBack.current = returnFocusTo;
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const within = (node: EventTarget | null) =>
      node instanceof Node &&
      (root.contains(node) ||
        document.getElementById(panelId)?.contains(node) === true);
    const enter = (event: FocusEvent) => {
      holdsFocus.current = within(event.target);
      if (!holdsFocus.current) focusedAtClose.current = false;
    };
    const leave = (event: FocusEvent) => {
      if (event.relatedTarget === null) {
        queueMicrotask(() => {
          holdsFocus.current = within(document.activeElement);
        });
        return;
      }
      holdsFocus.current = within(event.relatedTarget);
    };
    document.addEventListener("focusin", enter);
    document.addEventListener("focusout", leave);
    return () => {
      document.removeEventListener("focusin", enter);
      document.removeEventListener("focusout", leave);
    };
  }, [panelId]);
  useLayoutEffect(() => {
    if (
      quiet &&
      !wasQuiet.current &&
      (holdsFocus.current || focusedAtClose.current)
    ) {
      holdsFocus.current = false;
      handBack.current?.();
    }
    focusedAtClose.current = false;
    wasQuiet.current = quiet;
  }, [quiet]);
  const close = () => {
    const active = document.activeElement;
    focusedAtClose.current =
      active instanceof Node &&
      (rootRef.current?.contains(active) === true ||
        document.getElementById(panelId)?.contains(active) === true);
    setOpen(false);
  };
  const name = nameOf(props);
  const spoken = spokenOf(props, name);
  const modifier = state === "waiting" ? "offline" : state;
  const classes = [
    "sys-save",
    `sys-save--${modifier}`,
    quiet ? "sys-save--quiet" : "",
    justSaved && state === "saved" ? "sys-save--just" : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <span ref={rootRef} className={classes}>
      {quiet ? null : (
        <button
          ref={triggerRef}
          type="button"
          className="sys-save-btn"
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          aria-label={name}
          onClick={() => {
            if (open) {
              close();
              return;
            }
            focusedAtClose.current = false;
            triggerRef.current?.focus({ preventScroll: true });
            setOpen(true);
          }}
          {...tipUnless(name, wordsSayName(props) ? name : undefined)}
        >
          <Glyph state={state} />
          <Words props={props} name={name} />
        </button>
      )}
      <span className="sr-only" role="status">
        {spoken ?? ""}
      </span>
      <SavePopover
        {...props}
        open={open}
        onClose={close}
        triggerRef={triggerRef}
        panelId={panelId}
      />
    </span>
  );
}
