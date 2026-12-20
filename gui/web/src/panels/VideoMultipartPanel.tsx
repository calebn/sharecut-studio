import { useId } from "react";
import type { MultipartMediaKind, ObjectStoreProviderKind } from "../api";
import {
  useVideoMultipart,
  type VideoMultipartModel,
} from "../hooks/useVideoMultipart";
import { useModels } from "../models";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";

const SECTION_LABEL = "Multipart upload & bucket readiness";

const MEDIA_OPTIONS: readonly {
  readonly id: MultipartMediaKind;
  readonly label: string;
}[] = [
  { id: "video", label: "Video" },
  { id: "audio", label: "Audio" },
];

const PROVIDER_OPTIONS: readonly {
  readonly id: ObjectStoreProviderKind;
  readonly label: string;
}[] = [
  { id: "s3", label: "S3" },
  { id: "r2", label: "R2" },
  { id: "minio", label: "MinIO" },
  { id: "custom", label: "Custom" },
];

function formatByteCount(bytes: number): string {
  if (bytes >= 1_048_576) {
    return `${(bytes / 1_048_576).toFixed(1)} MiB`;
  }
  if (bytes >= 1024) {
    return `${Math.round(bytes / 1024)} KiB`;
  }
  return `${String(bytes)} B`;
}

export function VideoMultipartPanelView({
  model,
}: {
  readonly model: VideoMultipartModel;
}) {
  const sessionId = useId();
  const participantId = useId();
  const takeId = useId();
  const segmentIndexId = useId();
  const totalBytesId = useId();
  const projectedBytesId = useId();
  const prefixId = useId();
  const abortDaysId = useId();
  const expireDaysId = useId();

  const { planDraft, planResult, bucketDraft, bucketResult } = model;
  const busyReason = model.busy ? BUSY_REASON : undefined;
  const planDisabledReason = model.busy
    ? BUSY_REASON
    : (model.planValidationError ?? undefined);
  const bucketDisabledReason = model.busy
    ? BUSY_REASON
    : (model.bucketValidationError ?? undefined);

  const missingOrDrifted = bucketResult
    ? [
        ...bucketResult.missing_rule_ids.map((id) => ({
          id,
          label: `Create ${id}`,
        })),
        ...bucketResult.drifted_rule_ids.map((id) => ({
          id,
          label: `Update ${id}`,
        })),
      ]
    : [];

  return (
    <section
      className="video-multipart-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || undefined}
    >
      <div className="video-multipart-header">
        <h3 className="video-multipart-title">{SECTION_LABEL}</h3>
      </div>

      <form
        className="video-multipart-section"
        aria-label="Multipart upload planner"
        onSubmit={(event) => {
          event.preventDefault();
          void model.planUpload();
        }}
      >
        <h4 className="video-multipart-section-title">
          Multipart upload planner
        </h4>
        <div className="video-multipart-fields">
          <label className="video-multipart-field" htmlFor={sessionId}>
            Session ID
            <input
              id={sessionId}
              className="video-multipart-input"
              type="text"
              value={planDraft.sessionId}
              onChange={(event) =>
                model.updatePlanDraft({ sessionId: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={participantId}>
            Participant ID
            <input
              id={participantId}
              className="video-multipart-input"
              type="text"
              value={planDraft.participantId}
              onChange={(event) =>
                model.updatePlanDraft({ participantId: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={takeId}>
            Take ID
            <input
              id={takeId}
              className="video-multipart-input"
              type="text"
              value={planDraft.takeId}
              onChange={(event) =>
                model.updatePlanDraft({ takeId: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={segmentIndexId}>
            Segment index
            <input
              id={segmentIndexId}
              className="video-multipart-input"
              type="number"
              min={0}
              step={1}
              value={planDraft.segmentIndexText}
              onChange={(event) =>
                model.updatePlanDraft({ segmentIndexText: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={totalBytesId}>
            Segment bytes
            <input
              id={totalBytesId}
              className="video-multipart-input"
              type="number"
              min={1}
              step={1}
              value={planDraft.totalBytesText}
              onChange={(event) =>
                model.updatePlanDraft({ totalBytesText: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={projectedBytesId}>
            Projected session bytes
            <input
              id={projectedBytesId}
              className="video-multipart-input"
              type="number"
              min={planDraft.mediaKind === "video" ? 1 : 0}
              step={1}
              value={planDraft.projectedSessionBytesText}
              onChange={(event) =>
                model.updatePlanDraft({
                  projectedSessionBytesText: event.target.value,
                })
              }
            />
          </label>
        </div>

        <div className="video-multipart-row">
          <SegmentedControl label="Media kind" role="radiogroup">
            {MEDIA_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={planDraft.mediaKind === option.id}
                pressed={planDraft.mediaKind === option.id}
                disabledReason={busyReason}
                onClick={() => model.updatePlanDraft({ mediaKind: option.id })}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <ToggleButton
            quiet
            pressed={planDraft.bucketSupportsSha256}
            disabledReason={busyReason}
            onClick={() =>
              model.updatePlanDraft({
                bucketSupportsSha256: !planDraft.bucketSupportsSha256,
              })
            }
          >
            SHA-256 supported
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={planDraft.enforceQuota}
            disabledReason={busyReason}
            onClick={() =>
              model.updatePlanDraft({ enforceQuota: !planDraft.enforceQuota })
            }
          >
            Enforce quota
          </ToggleButton>
          <Button type="submit" disabledReason={planDisabledReason}>
            Plan multipart upload
          </Button>
        </div>

        {planResult ? (
          <div className="video-multipart-result" role="status">
            <div className="video-multipart-row">
              <Pill tone={planResult.quota.allowed ? "ok" : "warning"}>
                {planResult.quota.allowed ? "Allowed" : "Over quota"}
              </Pill>
              <Pill tone="neutral">
                {planResult.checksum_mode === "sha256"
                  ? "Checksum: SHA-256"
                  : "Checksum: Content-MD5"}
              </Pill>
              <span className="video-multipart-meta">
                {`${String(planResult.part_count)} parts · ${formatByteCount(planResult.part_size_bytes)} per part · ${String(planResult.missing_parts.length)} missing · ${String(planResult.complete_manifest.length)} complete`}
              </span>
            </div>
            <p className="video-multipart-meta">{planResult.object_key}</p>
          </div>
        ) : null}
      </form>

      <form
        className="video-multipart-section"
        aria-label="Bucket capability and lifecycle check"
        onSubmit={(event) => {
          event.preventDefault();
          void model.evaluateBucket();
        }}
      >
        <h4 className="video-multipart-section-title">
          Bucket lifecycle & capability check
        </h4>
        <div className="video-multipart-row">
          <SegmentedControl label="Storage provider" role="radiogroup">
            {PROVIDER_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={bucketDraft.provider === option.id}
                pressed={bucketDraft.provider === option.id}
                disabledReason={busyReason}
                onClick={() => model.updateBucketDraft({ provider: option.id })}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <ToggleButton
            quiet
            pressed={bucketDraft.supportsMultipart}
            disabledReason={busyReason}
            onClick={() =>
              model.updateBucketDraft({
                supportsMultipart: !bucketDraft.supportsMultipart,
              })
            }
          >
            Multipart
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={bucketDraft.supportsSha256Checksum}
            disabledReason={busyReason}
            onClick={() =>
              model.updateBucketDraft({
                supportsSha256Checksum: !bucketDraft.supportsSha256Checksum,
              })
            }
          >
            SHA-256
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={bucketDraft.supportsContentMd5}
            disabledReason={busyReason}
            onClick={() =>
              model.updateBucketDraft({
                supportsContentMd5: !bucketDraft.supportsContentMd5,
              })
            }
          >
            Content-MD5
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={bucketDraft.corsExposeEtag}
            disabledReason={busyReason}
            onClick={() =>
              model.updateBucketDraft({
                corsExposeEtag: !bucketDraft.corsExposeEtag,
              })
            }
          >
            CORS ETag
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={bucketDraft.includeLifecycleRules}
            disabledReason={busyReason}
            onClick={() =>
              model.updateBucketDraft({
                includeLifecycleRules: !bucketDraft.includeLifecycleRules,
              })
            }
          >
            Existing lifecycle
          </ToggleButton>
        </div>

        <div className="video-multipart-fields">
          <label className="video-multipart-field" htmlFor={prefixId}>
            Object prefix
            <input
              id={prefixId}
              className="video-multipart-input"
              type="text"
              value={bucketDraft.prefix}
              onChange={(event) =>
                model.updateBucketDraft({ prefix: event.target.value })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={abortDaysId}>
            Abort incomplete days
            <input
              id={abortDaysId}
              className="video-multipart-input"
              type="number"
              min={1}
              step={1}
              value={bucketDraft.abortIncompleteDaysText}
              onChange={(event) =>
                model.updateBucketDraft({
                  abortIncompleteDaysText: event.target.value,
                })
              }
            />
          </label>
          <label className="video-multipart-field" htmlFor={expireDaysId}>
            Expire days
            <input
              id={expireDaysId}
              className="video-multipart-input"
              type="number"
              min={1}
              step={1}
              value={bucketDraft.expireDaysText}
              onChange={(event) =>
                model.updateBucketDraft({ expireDaysText: event.target.value })
              }
            />
          </label>
        </div>

        <div className="video-multipart-row">
          <Button type="submit" disabledReason={bucketDisabledReason}>
            Check bucket
          </Button>
        </div>

        {bucketResult ? (
          <div className="video-multipart-result" role="status">
            <div className="video-multipart-row">
              <Pill tone={bucketResult.ready ? "ok" : "warning"}>
                {bucketResult.ready ? "Bucket ready" : "Bucket needs setup"}
              </Pill>
              <Pill
                tone={
                  bucketResult.lifecycle_status === "up_to_date"
                    ? "ok"
                    : "warning"
                }
              >
                {bucketResult.lifecycle_status === "up_to_date"
                  ? "Rules up to date"
                  : "Needs lifecycle update"}
              </Pill>
            </div>
            {bucketResult.blockers.length > 0 ? (
              <ul
                className="video-multipart-list"
                aria-label="Bucket capability blockers"
              >
                {bucketResult.blockers.map((blocker) => (
                  <li key={blocker} className="video-multipart-meta">
                    {blocker}
                  </li>
                ))}
              </ul>
            ) : null}
            {missingOrDrifted.length > 0 ? (
              <ul
                className="video-multipart-list"
                aria-label="Lifecycle rules to apply"
              >
                {missingOrDrifted.map((item) => (
                  <li key={item.label} className="video-multipart-meta">
                    {item.label}
                  </li>
                ))}
              </ul>
            ) : null}
            {bucketResult.warnings.length > 0 ? (
              <ul
                className="video-multipart-list"
                aria-label="Bucket capability warnings"
              >
                {bucketResult.warnings.map((warning) => (
                  <li key={warning} className="video-multipart-meta">
                    {warning}
                  </li>
                ))}
              </ul>
            ) : null}
            {bucketResult.expected_rules.length > 0 ? (
              <ul
                className="video-multipart-list"
                aria-label="Expected lifecycle rules"
              >
                {bucketResult.expected_rules.map((rule) => (
                  <li key={rule.rule_id} className="video-multipart-meta">
                    {`${rule.rule_id} (${rule.prefix})`}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </form>

      <InlineError message={model.error} origin="action" />
    </section>
  );
}

function VideoMultipartPanelHost({
  projectPath,
}: {
  readonly projectPath: string;
}) {
  const model = useVideoMultipart({ enabled: true, projectPath });
  return <VideoMultipartPanelView model={model} />;
}

/**
 * Host-only `PODCAST_VIDEO`-gated Video Multipart Direct-Upload & Bucket
 * Readiness panel (`VID-05` Slice 4): renders `null` with zero network calls
 * when video is disabled, for guests, or on Home.
 */
export function VideoMultipartPanel() {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const project = useDaw((s) => s.project);
  const projectPath = useDaw((s) => s.projectPath);
  return video &&
    guestMode === null &&
    project !== null &&
    projectPath !== "" ? (
    <VideoMultipartPanelHost projectPath={projectPath} />
  ) : null;
}
