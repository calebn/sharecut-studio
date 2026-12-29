import { StatusRow } from "../../system/StatusRow";
import { patchDeliverDraft } from "./deliverDraft";

export function DeliverSavingStatus({
  projectPath,
  unsaved,
  waiting,
}: {
  projectPath: string | null;
  unsaved: boolean;
  waiting: number;
}) {
  if (unsaved)
    return (
      <div className="stage-host-status" role="alert">
        <StatusRow
          density="alert"
          state="failed"
          title="Could not save your changes"
          detail="They are still on this page, but not in the project."
          action={{
            label: "Show the saved version",
            onAction: () =>
              projectPath &&
              patchDeliverDraft(projectPath, (d) => ({
                unsaved: false,
                epoch: d.epoch + 1,
                ackedAt: Date.now(),
              })),
          }}
        />
      </div>
    );
  if (waiting > 0)
    return (
      <div className="stage-host-status" role="status">
        <StatusRow
          density="alert"
          state="queued"
          title="Not saved yet"
          detail={`${waiting} waiting to send. Kept on this device.`}
        />
      </div>
    );
  return null;
}
