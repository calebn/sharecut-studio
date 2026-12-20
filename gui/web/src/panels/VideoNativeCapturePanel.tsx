import { useId } from "react";
import type {
  BackgroundUploadAction,
  NativeCaptureBackendKind,
  NativeCaptureBackendSnapshot,
  NativeCaptureRung,
  NativeHostFamily,
  NativeThermalState,
  ThermalPolicyDecisionResponse,
} from "../api";
import {
  useVideoNativeCapture,
  type VideoNativeCaptureModel,
} from "../hooks/useVideoNativeCapture";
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
import type { PillTone } from "../ui/pillClassName";

const SECTION_LABEL = "Native video capture";

const PLATFORM_OPTIONS: readonly {
  readonly id: NativeHostFamily | "auto";
  readonly label: string;
}[] = [
  { id: "auto", label: "Host OS" },
  { id: "ios", label: "iOS" },
  { id: "macos", label: "macOS" },
  { id: "windows", label: "Windows" },
  { id: "linux", label: "Linux" },
];

const THERMAL_OPTIONS: readonly {
  readonly id: NativeThermalState;
  readonly label: string;
}[] = [
  { id: "nominal", label: "Nominal" },
  { id: "fair", label: "Fair" },
  { id: "serious", label: "Serious" },
  { id: "critical", label: "Critical" },
];

const RUNG_OPTIONS: readonly {
  readonly id: NativeCaptureRung;
  readonly label: string;
}[] = [
  { id: "4k30", label: "4K30" },
  { id: "1080p60", label: "1080p60" },
  { id: "1080p30", label: "1080p30" },
  { id: "720p30", label: "720p30" },
  { id: "360p30", label: "360p30" },
  { id: "audio-only", label: "Audio-only" },
];

type BackendMediaProfile = {
  readonly framework: string;
  readonly maxRung: string;
  readonly hardwareEncoder: string;
  readonly supportedCodecs: string;
};

const BACKEND_PROFILES: Record<NativeCaptureBackendKind, BackendMediaProfile> =
  {
    avfoundation_cmaf: {
      framework: "AVFoundation",
      maxRung: "4K30",
      hardwareEncoder: "VideoToolbox hardware encoder available",
      supportedCodecs: "HEVC (H.265), H.264, AAC",
    },
    media_foundation_sink: {
      framework: "Media Foundation",
      maxRung: "4K30",
      hardwareEncoder: "Media Foundation hardware encoder available",
      supportedCodecs: "H.264, HEVC (H.265), AAC",
    },
    ffmpeg_v4l2: {
      framework: "PipeWire/V4L2",
      maxRung: "4K30",
      hardwareEncoder: "Hardware VA-API optional (x264 software fallback)",
      supportedCodecs: "H.264, AAC",
    },
  };

function formatHostFamily(family: NativeHostFamily | null): string {
  switch (family) {
    case "ios":
      return "iOS";
    case "macos":
      return "macOS";
    case "windows":
      return "Windows";
    case "linux":
      return "Linux";
    default:
      return "Unknown";
  }
}

function formatBackendSummary(backend: NativeCaptureBackendSnapshot): {
  readonly platformLabel: string;
  readonly profile: BackendMediaProfile | null;
} {
  return {
    platformLabel: formatHostFamily(backend.host_family),
    profile: backend.backend ? BACKEND_PROFILES[backend.backend] : null,
  };
}

function thermalTone(thermal: ThermalPolicyDecisionResponse): PillTone {
  if (
    thermal.stop_video ||
    thermal.notice_code === "thermal_serious_stepped_down" ||
    thermal.notice_code === "thermal_serious_floor"
  ) {
    return "warning";
  }
  return "ok";
}

function uploadActionLabel(action: BackgroundUploadAction): string {
  switch (action) {
    case "upload_next_part":
      return "Upload next part";
    case "refresh_presign_urls":
      return "Refresh presign URLs";
    case "wait_for_network":
      return "Wait for network";
    case "wait_for_unmetered_network":
      return "Wait for Wi-Fi or wired network";
    case "complete_multipart":
      return "Complete multipart upload";
  }
}

function renderPolicyToggle({
  label,
  checked,
  onChange,
}: {
  readonly label: string;
  readonly checked: boolean;
  readonly onChange: (next: boolean) => void;
}) {
  return (
    <label className="video-native-capture-check">
      <input
        type="checkbox"
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>{label}</span>
    </label>
  );
}

export function VideoNativeCapturePanelView({
  model,
}: {
  readonly model: VideoNativeCaptureModel;
}) {
  const participantInputId = useId();
  const remainingPartsInputId = useId();
  const presignedAtInputId = useId();
  const nowSecInputId = useId();
  const infoPlistInputId = useId();
  const privacyManifestInputId = useId();

  const { backend, sessionDraft, sessionDecision, privacyDraft, privacyAudit } =
    model;
  if (!backend) return null;

  const { platformLabel, profile } = formatBackendSummary(backend);
  const busyReason = model.busy ? BUSY_REASON : undefined;
  const sessionDisabledReason = model.busy
    ? BUSY_REASON
    : (model.sessionValidationError ?? undefined);
  const privacyDisabledReason = model.busy
    ? BUSY_REASON
    : (model.privacyValidationError ?? undefined);
  const activePlatformChoice = model.hostFamilyOverride ?? "auto";

  return (
    <section
      className="video-native-capture-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="video-native-capture-header">
        <div className="video-native-capture-row">
          <h3 className="video-native-capture-title">{SECTION_LABEL}</h3>
          <Pill tone="ok">{profile?.framework ?? "Unavailable"}</Pill>
        </div>
        <Button
          disabledReason={
            model.loading || model.busy
              ? "Refreshing capture backend status."
              : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh
        </Button>
      </div>

      <div className="video-native-capture-section">
        <div className="video-native-capture-header">
          <h4 className="video-native-capture-section-title">
            Native capture backend
          </h4>
          <SegmentedControl label="Target platform" role="radiogroup">
            {PLATFORM_OPTIONS.map((option) => {
              const selected = activePlatformChoice === option.id;
              return (
                <ToggleButton
                  key={option.id}
                  quiet
                  role="radio"
                  aria-checked={selected}
                  pressed={selected}
                  disabledReason={
                    model.loading || model.busy
                      ? "Switching capture platform."
                      : undefined
                  }
                  onClick={() =>
                    model.setHostFamilyOverride(
                      option.id === "auto" ? null : option.id,
                    )
                  }
                >
                  {option.label}
                </ToggleButton>
              );
            })}
          </SegmentedControl>
        </div>

        <p className="video-native-capture-meta">
          Platform: {platformLabel} ({backend.platform_name}) · Framework:{" "}
          {profile?.framework ?? "None"} · Container: {backend.container_format}{" "}
          ({backend.fragment_duration_sec}s fragments)
        </p>
        {profile ? (
          <p className="video-native-capture-meta">
            Max rung: {profile.maxRung} · {profile.hardwareEncoder} · Codecs:{" "}
            {profile.supportedCodecs}
          </p>
        ) : null}
        <div className="video-native-capture-row">
          <Pill
            tone={backend.supports_background_urlsession ? "ok" : "neutral"}
          >
            {backend.supports_background_urlsession
              ? "Background URLSession ready"
              : "Foreground upload only"}
          </Pill>
          <Pill tone={backend.supports_idle_timer ? "ok" : "neutral"}>
            {backend.supports_idle_timer
              ? "Idle timer lock available"
              : "No idle timer lock"}
          </Pill>
          <Pill tone={backend.requires_thermal_monitoring ? "ok" : "neutral"}>
            {backend.requires_thermal_monitoring
              ? "Thermal monitoring active"
              : "Thermal monitoring optional"}
          </Pill>
        </div>
        <p className="video-native-capture-meta">
          Required privacy keys:{" "}
          {backend.required_privacy_keys.length > 0
            ? backend.required_privacy_keys.join(", ")
            : "None required"}
        </p>
      </div>

      <form
        className="video-native-capture-section"
        onSubmit={(event) => {
          event.preventDefault();
          void model.evaluateSession();
        }}
      >
        <h4 className="video-native-capture-section-title">
          Thermal, idle timer &amp; background upload policy
        </h4>

        <div className="video-native-capture-fields">
          <label
            className="video-native-capture-field"
            htmlFor={participantInputId}
          >
            Participant ID
            <input
              id={participantInputId}
              className="video-native-capture-input"
              type="text"
              value={sessionDraft.participantId}
              onChange={(event) =>
                model.updateSessionDraft({ participantId: event.target.value })
              }
            />
          </label>
          <label
            className="video-native-capture-field"
            htmlFor={remainingPartsInputId}
          >
            Remaining parts
            <input
              id={remainingPartsInputId}
              className="video-native-capture-input"
              type="text"
              value={sessionDraft.remainingPartsText}
              onChange={(event) =>
                model.updateSessionDraft({
                  remainingPartsText: event.target.value,
                })
              }
            />
          </label>
          <label
            className="video-native-capture-field"
            htmlFor={presignedAtInputId}
          >
            Presigned at (s)
            <input
              id={presignedAtInputId}
              className="video-native-capture-input"
              type="number"
              min={0}
              step={1}
              value={sessionDraft.presignedAtSecText}
              onChange={(event) =>
                model.updateSessionDraft({
                  presignedAtSecText: event.target.value,
                })
              }
            />
          </label>
          <label className="video-native-capture-field" htmlFor={nowSecInputId}>
            Current time (s)
            <input
              id={nowSecInputId}
              className="video-native-capture-input"
              type="number"
              min={0}
              step={1}
              value={sessionDraft.nowSecText}
              onChange={(event) =>
                model.updateSessionDraft({ nowSecText: event.target.value })
              }
            />
          </label>
        </div>

        <div className="video-native-capture-row">
          <SegmentedControl label="Thermal state" role="radiogroup">
            {THERMAL_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={sessionDraft.thermalState === option.id}
                pressed={sessionDraft.thermalState === option.id}
                disabledReason={busyReason}
                onClick={() =>
                  model.updateSessionDraft({ thermalState: option.id })
                }
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </div>

        <div className="video-native-capture-row">
          <SegmentedControl label="Current rung" role="radiogroup">
            {RUNG_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={sessionDraft.currentRung === option.id}
                pressed={sessionDraft.currentRung === option.id}
                disabledReason={busyReason}
                onClick={() =>
                  model.updateSessionDraft({ currentRung: option.id })
                }
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </div>

        <div className="video-native-capture-row">
          {renderPolicyToggle({
            label: "Audio active",
            checked: sessionDraft.audioActive,
            onChange: (audioActive) =>
              model.updateSessionDraft({ audioActive }),
          })}
          {renderPolicyToggle({
            label: "App in foreground",
            checked: sessionDraft.appInForeground,
            onChange: (appInForeground) =>
              model.updateSessionDraft({ appInForeground }),
          })}
          {renderPolicyToggle({
            label: "Capturing video",
            checked: sessionDraft.isCapturingVideo,
            onChange: (isCapturingVideo) =>
              model.updateSessionDraft({ isCapturingVideo }),
          })}
          {renderPolicyToggle({
            label: "Finalizing flush",
            checked: sessionDraft.isFinalizingFlush,
            onChange: (isFinalizingFlush) =>
              model.updateSessionDraft({ isFinalizingFlush }),
          })}
          {renderPolicyToggle({
            label: "Network available",
            checked: sessionDraft.networkAvailable,
            onChange: (networkAvailable) =>
              model.updateSessionDraft({ networkAvailable }),
          })}
          {renderPolicyToggle({
            label: "Low power mode",
            checked: sessionDraft.lowPowerMode,
            onChange: (lowPowerMode) =>
              model.updateSessionDraft({ lowPowerMode }),
          })}
          {renderPolicyToggle({
            label: "Allows cellular",
            checked: sessionDraft.allowsCellular,
            onChange: (allowsCellular) =>
              model.updateSessionDraft({ allowsCellular }),
          })}
          {renderPolicyToggle({
            label: "On cellular",
            checked: sessionDraft.isCellular,
            onChange: (isCellular) => model.updateSessionDraft({ isCellular }),
          })}
        </div>

        {model.sessionValidationError ? (
          <p className="video-native-capture-hint">
            {model.sessionValidationError}
          </p>
        ) : null}

        <div className="video-native-capture-row">
          <Button type="submit" disabledReason={sessionDisabledReason}>
            Evaluate capture policy
          </Button>
        </div>

        {sessionDecision ? (
          <div className="video-native-capture-result">
            <div className="video-native-capture-row">
              <Pill tone={thermalTone(sessionDecision.thermal)}>
                {sessionDecision.thermal.current_rung} -&gt;{" "}
                {sessionDecision.thermal.target_rung}
              </Pill>
              <Pill tone={sessionDecision.audio_protected ? "ok" : "warning"}>
                {sessionDecision.audio_protected
                  ? "Audio recording protected"
                  : "Audio paused"}
              </Pill>
              <Pill
                tone={sessionDecision.disable_idle_timer ? "ok" : "neutral"}
              >
                {sessionDecision.disable_idle_timer
                  ? "Screen idle timer locked"
                  : "Screen idle timer unlocked"}
              </Pill>
            </div>
            <p className="video-native-capture-hint">
              {sessionDecision.thermal.user_message}
            </p>
            <p className="video-native-capture-meta">
              Video active: {sessionDecision.video_active ? "yes" : "no"} ·
              Flush required now:{" "}
              {sessionDecision.flush_required_now ? "yes" : "no"} · Idle reason:{" "}
              {sessionDecision.idle_timer.reason}
            </p>
            <p className="video-native-capture-meta">
              Background upload:{" "}
              {uploadActionLabel(sessionDecision.background_upload.action)} ·
              Next part:{" "}
              {sessionDecision.background_upload.next_part_number ?? "none"} ·
              Remaining parts:{" "}
              {sessionDecision.background_upload.remaining_parts} · Presign TTL
              left: {sessionDecision.background_upload.presign_remaining_sec}s ·{" "}
              {sessionDecision.background_upload.continue_while_suspended
                ? "Suspended upload allowed"
                : "Foreground upload only"}{" "}
              ({sessionDecision.background_upload.reason})
            </p>
          </div>
        ) : null}
      </form>

      <form
        className="video-native-capture-section"
        onSubmit={(event) => {
          event.preventDefault();
          void model.runPrivacyAudit();
        }}
      >
        <h4 className="video-native-capture-section-title">
          iOS privacy manifest audit
        </h4>

        <div className="video-native-capture-fields">
          <label
            className="video-native-capture-field"
            htmlFor={infoPlistInputId}
          >
            Info.plist path
            <input
              id={infoPlistInputId}
              className="video-native-capture-input"
              type="text"
              value={privacyDraft.infoPlistPath}
              onChange={(event) =>
                model.updatePrivacyDraft({ infoPlistPath: event.target.value })
              }
            />
          </label>
          <label
            className="video-native-capture-field"
            htmlFor={privacyManifestInputId}
          >
            Privacy manifest path
            <input
              id={privacyManifestInputId}
              className="video-native-capture-input"
              type="text"
              value={privacyDraft.privacyManifestPath}
              onChange={(event) =>
                model.updatePrivacyDraft({
                  privacyManifestPath: event.target.value,
                })
              }
            />
          </label>
        </div>

        {model.privacyValidationError ? (
          <p className="video-native-capture-hint">
            {model.privacyValidationError}
          </p>
        ) : null}

        <div className="video-native-capture-row">
          <Button type="submit" disabledReason={privacyDisabledReason}>
            Audit privacy manifest
          </Button>
        </div>

        {privacyAudit ? (
          <div className="video-native-capture-result">
            <div className="video-native-capture-row">
              <Pill tone={privacyAudit.valid ? "ok" : "warning"}>
                {privacyAudit.valid ? "Passed" : "Audit failed"}
              </Pill>
            </div>
            <p className="video-native-capture-meta">
              Info.plist: {privacyAudit.info_plist_relpath ?? "inline"} ·
              Privacy manifest:{" "}
              {privacyAudit.privacy_manifest_relpath ?? "inline"}
            </p>
            {privacyAudit.missing_keys.length > 0 ? (
              <p className="video-native-capture-meta">
                Missing keys: {privacyAudit.missing_keys.join(", ")}
              </p>
            ) : null}
            {privacyAudit.invalid_keys.length > 0 ? (
              <p className="video-native-capture-meta">
                Invalid keys: {privacyAudit.invalid_keys.join(", ")}
              </p>
            ) : null}
            {privacyAudit.missing_categories.length > 0 ? (
              <p className="video-native-capture-meta">
                Missing categories: {privacyAudit.missing_categories.join(", ")}
              </p>
            ) : null}
            {privacyAudit.invalid_categories.length > 0 ? (
              <p className="video-native-capture-meta">
                Invalid categories: {privacyAudit.invalid_categories.join(", ")}
              </p>
            ) : null}
            {privacyAudit.issues.length > 0 ? (
              <ul
                className="video-native-capture-list"
                aria-label="iOS privacy audit issues"
              >
                {privacyAudit.issues.map((issue, idx) => (
                  <li
                    key={`${String(idx)}:${issue}`}
                    className="video-native-capture-meta"
                  >
                    {issue}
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

function VideoNativeCapturePanelHost({
  projectPath,
}: {
  readonly projectPath: string;
}) {
  const model = useVideoNativeCapture({ enabled: true, projectPath });
  if (!model.visible) {
    if (!model.error) return null;
    return (
      <section
        className="video-native-capture-panel"
        aria-label={SECTION_LABEL}
      >
        <InlineError message={model.error} origin="action" />
        <div className="video-native-capture-row">
          <Button
            disabledReason={
              model.loading ? "Refreshing capture backend status." : undefined
            }
            onClick={() => void model.refresh()}
          >
            Retry
          </Button>
        </div>
      </section>
    );
  }
  return <VideoNativeCapturePanelView model={model} />;
}

/**
 * Host-only `PODCAST_VIDEO`-gated Native Video Capture & iOS Privacy Audit
 * panel (`VID-15` Slice 4): renders `null` with zero network calls when video
 * is disabled, for guests, on Home, or when `visible === false`.
 */
export function VideoNativeCapturePanel() {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const project = useDaw((s) => s.project);
  const projectPath = useDaw((s) => s.projectPath);
  return video &&
    guestMode === null &&
    project !== null &&
    projectPath !== "" ? (
    <VideoNativeCapturePanelHost projectPath={projectPath} />
  ) : null;
}
