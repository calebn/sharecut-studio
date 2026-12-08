import { useEffect, useState } from "react";
import { executePointerCommand } from "../../commands/pointer";
import { resolveParkedTarget } from "../../edit/pickupTarget";
import { useDawStore } from "../../state/dawStore";
import { sessionTargetSpokenText } from "../../system/sessionTargetText";
import { Button } from "../../ui";
import { STAGE_BODY_ID } from "../frame/StageFrameView";

const REPLACE_GONE_NOTE = "Those words changed. Select them again in Edit.";
const INSERT_GONE_NOTE =
  "The audio at that spot changed. Pick the spot again in Edit.";

function backToEdit() {
  useDawStore.getState().setPendingRecordTarget(null);
  void executePointerCommand("stage.edit").then(() => {
    document.getElementById(STAGE_BODY_ID)?.focus({ preventScroll: true });
  });
}

function noteText(
  pending: NonNullable<
    ReturnType<typeof useDawStore.getState>["pendingRecordTarget"]
  >,
  project: ReturnType<typeof useDawStore.getState>["project"],
): string {
  if (pending.kind !== "replace" && pending.kind !== "insert") return "";
  if (resolveParkedTarget(pending, project).kind === "gone") {
    return pending.kind === "insert" ? INSERT_GONE_NOTE : REPLACE_GONE_NOTE;
  }
  return sessionTargetSpokenText(
    pending.kind === "replace"
      ? { kind: "replace", fromSec: pending.from_sec, toSec: pending.to_sec }
      : { kind: "insert", atSec: pending.at_sec },
  );
}

export function PendingTargetNote() {
  const pending = useDawStore((s) => s.pendingRecordTarget);
  const project = useDawStore((s) => s.project);
  const [announced, setAnnounced] = useState("");
  const text = pending ? noteText(pending, project) : "";
  useEffect(() => {
    setAnnounced(text);
  }, [text]);
  if (pending?.kind !== "replace" && pending?.kind !== "insert") return null;
  const gone = resolveParkedTarget(pending, project).kind === "gone";
  const script = !gone && pending.kind === "replace" ? pending.script : null;
  return (
    <section aria-label="Record target" className="stage-host-record-target">
      <p className="stage-host-note" role="status">
        {announced}
      </p>
      {script ? <p className="sys-target-script">{script}</p> : null}
      {gone ? (
        <div className="stage-host-actions">
          <Button onClick={backToEdit}>Back to Edit</Button>
        </div>
      ) : null}
    </section>
  );
}
