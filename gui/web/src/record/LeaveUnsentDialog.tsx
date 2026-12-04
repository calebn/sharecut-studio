import { useId, useRef } from "react";
import { Button, Dialog } from "../ui";

export type LeaveUnsentDialogProps = {
  open: boolean;
  onFinishSending: () => void;
  onLeaveLater: () => void;
  onSaveLocalCopy?: () => void;
  downloadBusy?: boolean;
};

/**
 * Confirmation modal shown when a guest tries to leave while verified local
 * segments on this device have not yet been acknowledged by the host.
 */
export function LeaveUnsentDialog({
  open,
  onFinishSending,
  onLeaveLater,
  onSaveLocalCopy,
  downloadBusy = false,
}: LeaveUnsentDialogProps) {
  const descriptionId = useId();
  const primaryRef = useRef<HTMLButtonElement>(null);

  return (
    <Dialog
      open={open}
      onClose={onFinishSending}
      title="Recordings to send"
      descriptionId={descriptionId}
      initialFocusRef={primaryRef}
      panelClassName="sys-leave-dialog"
      footer={
        <div className="sys-leave-dialog-actions">
          <Button ref={primaryRef} variant="primary" onClick={onFinishSending}>
            Finish sending
          </Button>
          {onSaveLocalCopy ? (
            <Button
              variant="default"
              onClick={onSaveLocalCopy}
              disabledReason={downloadBusy ? "Preparing local copy" : undefined}
            >
              {downloadBusy ? "Preparing local copy…" : "Save a local copy"}
            </Button>
          ) : null}
          <Button variant="link" onClick={onLeaveLater}>
            Leave and finish later
          </Button>
        </div>
      }
    >
      <p id={descriptionId} className="sys-leave-dialog-copy">
        Part of your recording is still on this device. The host doesn’t have it
        yet.
      </p>
    </Dialog>
  );
}
