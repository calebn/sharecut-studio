import type { LiveApprovalChangedBand } from "../api";
import type { LiveApprovalModel } from "../hooks/useLiveApproval";
import { Button, Pill } from "../ui";
import { tip } from "../ui/tip";
import { SystemIcon } from "./SystemIcon";

export type LiveApprovalBarProps = {
  model: LiveApprovalModel;
};

const MAX_DISPLAYED_BANDS = 3;

function formatReviewerNames(
  approvals: Extract<LiveApprovalModel, { kind: "host" }>["approvals"],
): string[] {
  return approvals.map((a) =>
    a.pinned && a.version_label
      ? `${a.reviewer_label} (${a.version_label})`
      : a.reviewer_label,
  );
}

function hostDetail(
  model: Extract<LiveApprovalModel, { kind: "host" }>,
): string {
  const names = formatReviewerNames(model.approvals);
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

function changedBandsSummary(
  bands: readonly LiveApprovalChangedBand[] | undefined,
): { text: string; title?: string } | null {
  if (!bands || bands.length === 0) return null;
  const full = bands.map((b) => b.summary).join(" · ");
  if (bands.length <= MAX_DISPLAYED_BANDS) {
    return { text: full };
  }
  const head = bands
    .slice(0, MAX_DISPLAYED_BANDS)
    .map((b) => b.summary)
    .join(" · ");
  return {
    text: `${head} (+${bands.length - MAX_DISPLAYED_BANDS} more)`,
    title: full,
  };
}

function guestDetailText(
  model: Extract<LiveApprovalModel, { kind: "guest" }>,
): string {
  const target =
    model.pinned && model.versionLabel ? model.versionLabel : "the current cut";
  if (model.status === "approved") {
    return model.canApprove
      ? `You approved ${target}`
      : model.pinned && model.versionLabel
        ? `Episode approved for ${model.versionLabel}`
        : "Episode approved for the current cut";
  }
  if (model.status === "changed_since_approved") {
    if (model.pinned) return "Published version changed after approval";
    return model.canApprove
      ? "Audio was edited after your approval"
      : "Audio was edited after approval";
  }
  return model.pinned && model.versionLabel
    ? `Ready to approve ${model.versionLabel}?`
    : "Ready to approve this episode?";
}

/**
 * Calm episode-level live and pinned-version approval bar shown in Review for
 * guests and for hosts once an approval exists. Never blocks host edits or delivery.
 */
export function LiveApprovalBar({ model }: LiveApprovalBarProps) {
  if (model.kind === "host") {
    const isApproved = model.status === "approved";
    const bands = isApproved
      ? null
      : changedBandsSummary(
          model.changedBands && model.changedBands.length > 0
            ? model.changedBands
            : model.approvals.flatMap((a) => a.changed_bands ?? []),
        );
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
          {bands ? (
            <span className="sys-live-approval-bands" {...tip(bands.title)}>
              {bands.text}
            </span>
          ) : null}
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

  const bands =
    model.status === "changed_since_approved"
      ? changedBandsSummary(model.changedBands)
      : null;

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
              {guestDetailText(model)}
            </span>
          </>
        ) : model.status === "changed_since_approved" ? (
          <>
            <Pill tone="warning" className="sys-live-approval-pill">
              <SystemIcon name="triangle-alert" size={14} />
              <span>Changed since approved</span>
            </Pill>
            <span className="sys-live-approval-detail">
              {guestDetailText(model)}
            </span>
            {bands ? (
              <span className="sys-live-approval-bands" {...tip(bands.title)}>
                {bands.text}
              </span>
            ) : null}
          </>
        ) : (
          <span className="sys-live-approval-detail">
            {guestDetailText(model)}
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
