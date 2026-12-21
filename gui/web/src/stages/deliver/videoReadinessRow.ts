import type { VideoExportReadinessResponse } from "../../api/videoExport";
import { plural, type ReadinessRow } from "./deliverLogic";

export type VideoReadinessState =
  | "loading"
  | "error"
  | VideoExportReadinessResponse;

const FIX_VIDEO = {
  label: "Fix",
  name: "Fix video export",
  stage: "edit" as const,
  target: "video",
};

function readyDetail(res: VideoExportReadinessResponse): string {
  if (res.encoder_tier === "hw") {
    return res.encoder_name
      ? `Ready (${res.encoder_name})`
      : "Ready (hardware)";
  }
  if (res.encoder_tier === "openh264") {
    return "Ready (software H.264)";
  }
  return "Ready";
}

function attentionDetail(res: VideoExportReadinessResponse): string {
  const parts: string[] = [];
  if ((res.missing_media_count ?? 0) > 0) {
    parts.push(`${String(res.missing_media_count)} missing media`);
  }
  if ((res.unsynced_cameras ?? 0) > 0) {
    parts.push(plural(res.unsynced_cameras ?? 0, "unsynced camera"));
  }
  if (res.master_audio_present === false) {
    parts.push("Master audio missing");
  }
  if (res.encoder_tier === "none") {
    parts.push("No video encoder");
  }
  if (parts.length > 0) return parts.join(" · ");
  const blocker = res.blockers?.find((entry) => entry.trim().length > 0);
  if (blocker) return blocker.trim();
  const warning = res.warnings?.find((entry) => entry.trim().length > 0);
  if (warning) return warning.trim();
  return res.status === "blocked"
    ? "Video export blocked"
    : "Check video settings";
}

/** Map `GET /api/video/export/readiness` (plus loading/error) into a Deliver `ReadinessRow`. */
export function videoReadinessRow(
  state: VideoReadinessState | null,
): ReadinessRow | null {
  if (state === null) return null;
  if (state === "loading") {
    return {
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Checking video export…",
    };
  }
  if (state === "error") {
    return {
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Could not check video export",
      fix: FIX_VIDEO,
    };
  }
  if (state.visible === false) return null;
  if (state.status === "ready") {
    return {
      id: "video",
      state: "done",
      title: "Video",
      detail: readyDetail(state),
    };
  }
  return {
    id: "video",
    state: "needs-you",
    title: "Video",
    detail: attentionDetail(state),
    fix: FIX_VIDEO,
  };
}
