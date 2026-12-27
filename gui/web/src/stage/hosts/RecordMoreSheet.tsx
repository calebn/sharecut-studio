import { type ComponentProps, useEffect, useId } from "react";
import { useViewportClass } from "../../hooks/useViewportClass";
import { UploadStatus } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { Sheet } from "../../system/Sheet";
import { Button, ToggleButton } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";

export type RecordMoreSheetProps = {
  open: boolean;
  onOpenChange?: (open: boolean) => void;
  onClose: () => void;
  busy: boolean;
  upload: ComponentProps<typeof UploadStatus>["progress"];
  keeperActions: ComponentProps<typeof UploadStatus>["actions"];
  kept?: ComponentProps<typeof UploadStatus>["kept"];
  stopped: boolean;
  onResumeUpload: () => void;
  removedInvite: boolean;
  onInvite: () => void;
  guestsSeeNotes: boolean;
  onGuestsSeeNotesChange: (enabled: boolean) => void;
  guestsSeeNotesError?: string | null;
  /** "Quiet please countdown": the 3 second count before the first take. */
  preRollEnabled: boolean;
  onPreRollChange: (enabled: boolean) => void;
  /** Why the countdown setting cannot change now. */
  preRollReason?: string;
  onDevices: () => void;
  onRoomTone: () => void;
  /** Why Room tone cannot start now, such as a running take. */
  roomToneReason?: string;
  /** The host's own mic is part of the session. */
  micOn: boolean;
  onMicChange: (on: boolean) => void;
  /** Why the mic switch cannot change now, such as a running take. */
  micReason?: string;
};

export function RecordMoreSheet({
  open,
  onOpenChange,
  onClose,
  busy,
  upload,
  keeperActions,
  stopped,
  onResumeUpload,
  removedInvite,
  onInvite,
  guestsSeeNotes,
  onGuestsSeeNotesChange,
  guestsSeeNotesError,
  preRollEnabled,
  onPreRollChange,
  preRollReason,
  onDevices,
  onRoomTone,
  roomToneReason,
  micOn,
  onMicChange,
  micReason,
  kept,
}: RecordMoreSheetProps) {
  useEffect(() => {
    onOpenChange?.(open);
    return () => onOpenChange?.(false);
  }, [onOpenChange, open]);
  const helpId = useId();
  const micHelpId = useId();
  const toneHelpId = useId();
  const preRollHelpId = useId();
  // Its floating button would cover the dock (video-workspace.css).
  const phone = useViewportClass() === "phone";
  const hasVideo = useDawStore((s) => s.programSession !== null);
  const waitReason = busy ? BUSY_REASON : undefined;
  const preRollUnavailable = preRollReason ?? waitReason;
  const micUnavailable = micReason ?? waitReason;
  const preRollHelp =
    "Counts down 3 seconds in everyone’s room before the first take. Tap Record again to start sooner.";
  const micHelp = micOn
    ? "On: your mic is recorded with everyone else."
    : "Off: you run the session without recording your own mic. Start needs a guest to have accepted.";
  return (
    <Sheet form="centered" title="More" open={open} onClose={onClose}>
      <div className="stack">
        <UploadStatus
          progress={upload}
          stopped={stopped}
          segmentList={false}
          onResume={onResumeUpload}
          actions={keeperActions}
          kept={kept}
        />
        {removedInvite ? (
          <p className="stage-host-note">
            A removed participant’s invite is closed to new participants. Use
            Invite and links to replace that role’s link; existing recording
            access remains available to participants who still hold a valid
            lease.
          </p>
        ) : null}
        <ToggleButton
          pressed={guestsSeeNotes}
          aria-describedby={busy ? undefined : helpId}
          aria-disabled={busy || undefined}
          tip={busy ? BUSY_REASON : undefined}
          onClick={() => {
            if (!busy) {
              onGuestsSeeNotesChange(!guestsSeeNotes);
            }
          }}
        >
          Guests see comments
        </ToggleButton>
        <p id={helpId} className="stage-host-note">
          Off: guests see their own comments and everyone’s markers. On: they
          also see other people’s comments.
        </p>
        <div role="status">
          {guestsSeeNotesError ? (
            <p className="inline-error pipeline-error">{guestsSeeNotesError}</p>
          ) : null}
        </div>
        <div role="status" className="sr-only">
          {preRollReason === undefined || micReason === undefined
            ? waitReason
            : null}
        </div>
        <ToggleButton
          pressed={preRollEnabled}
          aria-describedby={preRollHelpId}
          aria-disabled={preRollUnavailable !== undefined || undefined}
          tip={preRollUnavailable}
          onClick={() => {
            if (preRollUnavailable === undefined) {
              onPreRollChange(!preRollEnabled);
            }
          }}
        >
          Quiet please countdown
        </ToggleButton>
        <p
          id={preRollHelpId}
          className="stage-host-note stage-host-setting-note"
        >
          <span>{preRollUnavailable ?? preRollHelp}</span>
          {busy && preRollReason === undefined ? (
            <span aria-hidden="true">{preRollHelp}</span>
          ) : null}
        </p>
        <ToggleButton
          pressed={micOn}
          aria-describedby={micHelpId}
          aria-disabled={micUnavailable !== undefined || undefined}
          tip={micUnavailable}
          onClick={() => {
            if (micUnavailable === undefined) {
              onMicChange(!micOn);
            }
          }}
        >
          Record my mic
        </ToggleButton>
        <p id={micHelpId} className="stage-host-note stage-host-setting-note">
          <span>{micUnavailable ?? micHelp}</span>
          {busy && micReason === undefined ? (
            <span aria-hidden="true">{micHelp}</span>
          ) : null}
        </p>
        <Button onClick={onDevices}>Devices…</Button>
        <Button
          aria-describedby={toneHelpId}
          disabledReason={roomToneReason}
          onClick={() => {
            onClose();
            onRoomTone();
          }}
        >
          Room tone
        </Button>
        <p id={toneHelpId} className="stage-host-note">
          {roomToneReason ??
            "Records 1 minute of room tone on ready devices. To replace your saved room tone, use Devices."}
        </p>
        <Button onClick={onInvite}>Invite and links…</Button>
        {phone && hasVideo ? (
          <Button
            onClick={() => {
              onClose();
              useDawStore.getState().patchProgramSession({ studioOpen: true });
            }}
          >
            Video studio…
          </Button>
        ) : null}
      </div>
    </Sheet>
  );
}
