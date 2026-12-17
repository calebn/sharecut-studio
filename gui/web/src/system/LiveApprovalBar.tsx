import type { LiveApprovalModel } from "../hooks/useLiveApproval";
import { Button, Pill } from "../ui";
import { SystemIcon } from "./SystemIcon";

export type LiveApprovalBarProps = {
  model: LiveApprovalModel;
};

function hostDetail(
  model: Extract<LiveApprovalModel, { kind: "host" }>,
): string {
  const names = model.approvals.map((a) => a.reviewer_label);
  if (model.status === "approved") {
    return names.length === 1
      ? `Approved by ${names[0]}`
      : `Approved by ${names.length} reviewers`;
  }
  if (model.changedCount === 1 && model.approvedCount === 0) {
    return `${names[0] ?? "Reviewer"}'s approval predates recent edits`;
  }
  if (model.approvedCount > 0) {
    return `${model.changedCount} changed since approved · ${model.approvedCount} current`;
  }
  return `${model.changedCount} approvals predate recent edits`;
}

/**
 * Calm episode-level live approval bar shown in Review for unpinned live guests
 * and for hosts once an approval exists. Never blocks host edits or delivery.
 */
export function LiveApprovalBar({ model }: LiveApprovalBarProps) {
  if (model.kind === "host") {
    const isApproved = model.status === "approved";
    return (
      <section
        className="sys-live-approval"
        aria-label="Episode approval"
        data-approval-status={model.status}
      >
        <div className="sys-live-approval-main">
          <Pill
            tone={isApproved ? "ok" : "warning"}
            className="sys-live-approval-pill"
          >
            <SystemIcon
              name={isApproved ? "circle-check" : "triangle-alert"}
              size={14}
            />
            <span>{isApproved ? "Approved" : "Changed since approved"}</span>
          </Pill>
          <span className="sys-live-approval-detail">{hostDetail(model)}</span>
        </div>
        <div className="sys-live-approval-actions">
          <Button
            variant="link"
            disabledReason={model.busy ? "Clearing approval…" : undefined}
            onClick={() => model.onClear()}
          >
            Clear
          </Button>
        </div>
      </section>
    );
  }

  return (
    <section
      className="sys-live-approval"
      aria-label="Episode approval"
      data-approval-status={model.status}
    >
      <div className="sys-live-approval-main">
        {model.status === "approved" ? (
          <>
            <Pill tone="ok" className="sys-live-approval-pill">
              <SystemIcon name="circle-check" size={14} />
              <span>Approved</span>
            </Pill>
            <span className="sys-live-approval-detail">
              {model.canApprove
                ? "You approved the current cut"
                : "Episode approved for the current cut"}
            </span>
          </>
        ) : model.status === "changed_since_approved" ? (
          <>
            <Pill tone="warning" className="sys-live-approval-pill">
              <SystemIcon name="triangle-alert" size={14} />
              <span>Changed since approved</span>
            </Pill>
            <span className="sys-live-approval-detail">
              {model.canApprove
                ? "Audio was edited after your approval"
                : "Audio was edited after approval"}
            </span>
          </>
        ) : (
          <span className="sys-live-approval-detail">
            Ready to approve this episode?
          </span>
        )}
      </div>
      {model.canApprove ? (
        <div className="sys-live-approval-actions">
          {model.status === "approved" ||
          model.status === "changed_since_approved" ? (
            <Button
              variant="link"
              disabledReason={model.busy ? "Updating approval…" : undefined}
              onClick={model.onClear}
            >
              Withdraw
            </Button>
          ) : null}
          {model.status !== "approved" ? (
            <Button
              variant={
                model.status === "changed_since_approved"
                  ? "primary"
                  : "default"
              }
              disabledReason={model.busy ? "Saving approval…" : undefined}
              onClick={model.onApprove}
            >
              <SystemIcon name="check" size={14} />
              <span>
                {model.status === "changed_since_approved"
                  ? "Re-approve episode"
                  : "Approve episode"}
              </span>
            </Button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
