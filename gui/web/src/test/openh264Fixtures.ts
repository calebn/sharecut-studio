import type {
  OpenH264StatusResponse,
  OpenH264ViewPayload,
} from "../types/api.generated";

export const CISCO_LICENSE_URL = "https://www.openh264.org/BINARY_LICENSE.txt";

const NOT_INSTALLED_VIEW: OpenH264ViewPayload = {
  visible: true,
  eligible: true,
  toggle_checked: false,
  toggle_enabled: true,
  requires_consent_ack: true,
  attribution_text: "OpenH264 Video Codec provided by Cisco Systems, Inc.",
  license_url: CISCO_LICENSE_URL,
  status_badge: "Not installed",
  detail_text: "No hardware H.264 encoder detected. Enable OpenH264.",
  can_uninstall: false,
  encoder_profile: "constrained_baseline",
  max_resolution: "1080p",
};

/** A status answer whose view is the not-installed view with `view` laid over it. */
export function openH264Status(
  view: Partial<OpenH264ViewPayload> = {},
): OpenH264StatusResponse {
  const merged = { ...NOT_INSTALLED_VIEW, ...view };
  return {
    eligibility: {
      target_os: "linux",
      target_arch: "x86_64",
      eligible: merged.eligible,
      recommended: true,
      reason: "eligible",
      attribution_text: merged.attribution_text,
      license_url: merged.license_url,
    },
    state: {
      status: "not_installed",
      user_acknowledged_cisco_notice: false,
    },
    view: merged,
    video_ever_used: true,
    video_gate_enabled: true,
  };
}

export const ENABLED_VIEW: Partial<OpenH264ViewPayload> = {
  toggle_checked: true,
  requires_consent_ack: false,
  status_badge: "Enabled",
  detail_text: "OpenH264 2.4.1 active (Constrained Baseline, 1080p).",
  can_uninstall: true,
};

export const DISABLED_CACHED_VIEW: Partial<OpenH264ViewPayload> = {
  toggle_checked: false,
  requires_consent_ack: false,
  status_badge: "Disabled (cached)",
  detail_text: "OpenH264 2.4.1 cached locally for offline re-enable.",
  can_uninstall: true,
};
