import { type ComponentProps, useId } from "react";
import { useLongPress } from "../hooks/useLongPress";
import { useDawStore } from "../state/dawStore";
import { type CoachHint, CoachTip } from "./CoachTip";
import { VerbButton } from "./VerbButton";
import { hintOf, verbOf } from "./verbDisplay";

type HistoryVerbButtonProps = Omit<
  ComponentProps<typeof VerbButton>,
  "aria-disabled" | "aria-describedby"
> & {
  unavailable: boolean;
  reason?: string | undefined;
};

export function HistoryVerbButton({
  unavailable,
  reason,
  onClick,
  title,
  className,
  ...rest
}: HistoryVerbButtonProps) {
  const noteId = useId();
  const note = unavailable ? reason : undefined;
  const shownTitle = unavailable ? note : title;
  const button = (
    <VerbButton
      {...rest}
      {...(unavailable ? { "aria-disabled": true } : {})}
      {...(note ? { "aria-describedby": noteId } : {})}
      {...(shownTitle ? { title: shownTitle } : {})}
      onClick={
        unavailable
          ? note
            ? () => useDawStore.getState().announceStatus(note)
            : undefined
          : onClick
      }
    />
  );
  const noteEl = note ? (
    <span id={noteId} className="sr-only">
      {note}
    </span>
  ) : null;
  // Keep an optional slot class (like .sys-header-redo) around both the button
  // and its sr-only note so hiding Redo in CSS hides the note too and preserves
  // :last-child semantics inside .sys-header-history.
  return className ? (
    <span className={className}>
      {button}
      {noteEl}
    </span>
  ) : (
    <>
      {button}
      {noteEl}
    </>
  );
}

export type HistoryButtonsProps = {
  loading?: boolean;
  canUndo?: boolean;
  canRedo?: boolean;
  undoReason?: string;
  undoStep?: string;
  redoReason?: string;
  undoHint?: CoachHint;
  onUndo?: () => void;
  onRedo?: () => void;
  onHistory?: () => void;
};

export function HistoryButtons({
  placement = "header",
  narrowRedo = false,
  loading = false,
  canUndo = true,
  canRedo = true,
  undoReason,
  undoStep,
  redoReason,
  undoHint,
  onUndo,
  onRedo,
  onHistory,
}: HistoryButtonsProps & {
  placement?: "header" | "player";
  narrowRedo?: boolean;
}) {
  const historyPress = useLongPress(() => onHistory?.());
  const undoTitle =
    loading || !canUndo
      ? undefined
      : undoStep && `Undo ${undoStep}${hintOf(verbOf("undo"))}`;
  return (
    <span
      className={
        placement === "player" ? "sys-player-history" : "sys-header-history"
      }
      onContextMenu={
        onHistory
          ? (event) => {
              event.preventDefault();
              onHistory();
            }
          : undefined
      }
      {...(onHistory ? historyPress : {})}
    >
      <CoachTip
        edge
        align="end"
        placement={placement === "player" ? "above" : "below"}
        text={undoHint?.text ?? ""}
        shown={undoHint?.shown ?? false}
        onDismiss={undoHint?.onDismiss}
        onPress={undoHint?.onDismiss}
      >
        <HistoryVerbButton
          verb="undo"
          unavailable={loading || !canUndo}
          reason={loading ? undefined : undoReason}
          {...(undoTitle ? { title: undoTitle } : {})}
          onClick={onUndo}
        />
      </CoachTip>
      <HistoryVerbButton
        verb="redo"
        className={narrowRedo ? "sys-header-redo" : undefined}
        unavailable={loading || !canRedo}
        reason={loading ? undefined : redoReason}
        onClick={onRedo}
      />
    </span>
  );
}
