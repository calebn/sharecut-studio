import { isTauri } from "@tauri-apps/api/core";
import {
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { HOLD_TEXT } from "../state/editHold";
import { storageSentence } from "../state/storageHealth";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/InlineError";
import { SAVED_COPY_TEXT, type SaveIndicatorProps } from "./SaveIndicator";

export type SavePopoverProps = SaveIndicatorProps & {
  open: boolean;
  onClose: () => void;
  triggerRef: RefObject<HTMLElement | null>;
  panelId: string;
};

const JUST_NOW_MS = 60_000;

const COPY_NOTE =
  "A zip of the project file and its words as last saved: your edits, not the audio.";

const REVEAL_NOTE =
  "Shows episode.sharecut in its folder: the project file as last saved, your edits, not the audio.";

function changes(count: number): string {
  return count === 1 ? "1 change" : `${count} changes`;
}

function words(props: SaveIndicatorProps): { title: string; body: string } {
  const count = props.waiting ?? 0;
  switch (props.state) {
    case "saved": {
      const recent =
        props.savedAtMs !== undefined &&
        Date.now() - props.savedAtMs <= JUST_NOW_MS;
      return {
        title: recent ? "Saved just now" : "All changes saved",
        body: "Your changes are saved in the project file.",
      };
    }
    case "saving":
      return {
        title: "Saving",
        body: "Your latest change is on its way to the project file.",
      };
    case "offline":
    case "waiting": {
      if (props.hold)
        return { title: "Not saved yet", body: HOLD_TEXT[props.hold] };
      const to = props.state === "waiting" ? "send to the host" : "send";
      return {
        title: "Not saved yet",
        body:
          count === 1
            ? `1 change is waiting to ${to}. It is kept on this device and sends on its own.`
            : `${count} changes are waiting to ${to}. They are kept on this device and send on their own.`,
      };
    }
    case "away": {
      const lead =
        props.cause === "device"
          ? "You're offline."
          : "The host can't be reached.";
      const kept = count
        ? ` ${changes(count)} ${count === 1 ? "is" : "are"} kept on this device.`
        : "";
      return {
        title: "Not saved yet",
        body: `${lead}${kept} This page keeps trying.`,
      };
    }
    case "unreachable":
      return {
        title: "Saved copy",
        body: count
          ? `${SAVED_COPY_TEXT} ${changes(count)} ${count === 1 ? "is" : "are"} waiting to send.`
          : SAVED_COPY_TEXT,
      };
    case "unkept":
      return {
        title: "Not kept on this device",
        body: storageSentence(props.storageCause ?? "blocked"),
      };
    case "failed":
      if (props.failure === "project-unavailable") {
        return {
          title: "Project can't be saved",
          body: `The project file is missing or damaged, so nothing can be saved.${props.reason ? ` ${props.reason}` : ""}`,
        };
      }
      if (props.failure === "unreadable") {
        return {
          title: "Save failed",
          body: "The changes kept on this device can't be read. Retry reads them again.",
        };
      }
      return {
        title: "Not saved yet",
        body: `We can't tell if your last change was saved.${
          props.kept
            ? " It is kept on this device. Retry sends it again."
            : " Needs attention shows what to check."
        }`,
      };
  }
}

function copyNotes(props: SaveIndicatorProps, desktop: boolean): string[] {
  const notes = [desktop ? REVEAL_NOTE : COPY_NOTE];
  if (props.waiting) {
    notes.push(
      `${changes(props.waiting)} waiting to send ${props.waiting === 1 ? "is" : "are"} not in ${desktop ? "the file yet" : "this copy"}.`,
    );
  }
  if (props.state === "failed" && props.failure === "unknown") {
    notes.push(
      desktop
        ? "Your last change may not be in the file yet."
        : "Your last change may not be in this copy.",
    );
  }
  notes.push(
    desktop
      ? "Copy the whole episode folder somewhere safe to keep this version."
      : "To use it, unzip it into a new, empty folder.",
  );
  return notes;
}

export function SavePopover({
  open,
  onClose,
  triggerRef,
  panelId,
  ...props
}: SavePopoverProps) {
  const firstRef = useRef<HTMLButtonElement>(null);
  const bodyId = useId();
  const [error, setError] = useState<string | null>(null);
  const desktop = isTauri();
  const { title, body } = words(props);
  const { action } = props;
  const { onDownload } = props;

  const actionKind = action?.kind;
  const hasDownload = onDownload !== undefined;
  useLayoutEffect(() => {
    if (!open) return;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const hasActions = actionKind !== undefined || hasDownload;
    const target = hasActions
      ? firstRef.current
      : document
          .getElementById(panelId)
          ?.querySelector<HTMLElement>(".dialog-close");
    target?.focus({ preventScroll: true });
  }, [open, actionKind, hasDownload, panelId]);

  const [, setTick] = useState(0);
  const savedAtMs = props.state === "saved" ? props.savedAtMs : undefined;
  useEffect(() => {
    if (!open || savedAtMs === undefined) return;
    const left = savedAtMs + JUST_NOW_MS - Date.now();
    if (left < 0) return;
    const timer = window.setTimeout(() => setTick((n) => n + 1), left + 1);
    return () => window.clearTimeout(timer);
  }, [open, savedAtMs]);

  const runAction = () => {
    if (!action) return;
    onClose();
    action.run();
  };
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (!open) setError(null);
  }
  const [pending, setPending] = useState(false);
  const pendingRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!open) controllerRef.current?.abort();
  }, [open]);
  useEffect(() => () => controllerRef.current?.abort(), []);
  const download = async () => {
    if (pendingRef.current || !onDownload) return;
    pendingRef.current = true;
    setPending(true);
    setError(null);
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      await onDownload(controller.signal);
    } catch {
      if (!controller.signal.aborted) {
        setError(
          desktop
            ? "Couldn't show the project file. Try again."
            : "Couldn't download a copy. Try again.",
        );
      }
    } finally {
      pendingRef.current = false;
      if (controllerRef.current === controller) controllerRef.current = null;
      setPending(false);
    }
  };

  return (
    <Dialog
      outsideDismissal="preserve-focus"
      open={open}
      onClose={onClose}
      title={title}
      panelId={panelId}
      descriptionId={bodyId}
      initialFocusRef={firstRef}
      panelClassName="sys-save-popover"
      anchor={{
        reason: "The save details stay beside the light they explain.",
        ref: triggerRef,
      }}
    >
      <p id={bodyId}>{body}</p>
      {onDownload
        ? copyNotes(props, desktop).map((note) => (
            <p key={note} className="sys-save-popover-note">
              {note}
            </p>
          ))
        : null}
      <InlineError message={error} origin="action" />
      {action || onDownload ? (
        <div className="sys-save-popover-actions">
          {action ? (
            <Button ref={firstRef} onClick={runAction}>
              {action.kind === "retry" ? "Retry" : "Open Needs attention"}
            </Button>
          ) : null}
          {onDownload ? (
            <Button
              ref={action ? undefined : firstRef}
              aria-busy={pending || undefined}
              onClick={() => void download()}
            >
              {desktop ? "Show the project file" : "Download a copy"}
            </Button>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  );
}
