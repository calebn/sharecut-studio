import type {
  VideoCameraMediaResponse,
  VideoCameraResponse,
  VideoFolderDiscoveryResponse,
  VideoFolderPersonResponse,
} from "../api";
import type { ProgramFramingView } from "../types/project.generated";

/** The words of the Cameras panel for a camera, its files and a scanned folder. */

export function mediaSummary(media: VideoCameraMediaResponse): string {
  const parts = [media.display_path];
  const rotated = media.rotation === 90 || media.rotation === 270;
  const dispW =
    media.display_width && media.display_width > 0
      ? media.display_width
      : rotated
        ? media.height
        : media.width;
  const dispH =
    media.display_height && media.display_height > 0
      ? media.display_height
      : rotated
        ? media.width
        : media.height;
  if (dispW && dispH) {
    parts.push(`${dispW}x${dispH}`);
  }
  if (media.codec) {
    parts.push(media.codec);
  }
  if (media.storage_mode) {
    parts.push(media.storage_mode);
  }
  return parts.join(" · ");
}

const SYNC_METHOD_LABELS: Readonly<Record<string, string>> = {
  ledger: "from the recording",
  audio: "by sound",
  clap: "by a clap",
  timecode: "by timecode",
  manual: "by hand",
};

export function syncSummaryLabel(media: VideoCameraMediaResponse): string {
  const used = media.sync.find((row) => row.synced);
  if (!media.synced || !used) return "Needs sync";
  return ["Synced", SYNC_METHOD_LABELS[used.method]].filter(Boolean).join(" ");
}

/** The camera's label, with its ID where two cameras share a label. */
export function cameraName(
  camera: VideoCameraResponse,
  cameras: readonly VideoCameraResponse[],
): string {
  const name = camera.label.trim() || camera.camera_id;
  const shared = cameras.some(
    (other) => other !== camera && other.label.trim() === camera.label.trim(),
  );
  return shared ? `${name} (${camera.camera_id})` : name;
}

export function framingBadgeLabel(
  framing: ProgramFramingView | null,
): string | null {
  if (!framing) return null;
  return framing.zoom > 1.005
    ? `${framing.aspect} · ${framing.zoom.toFixed(2)}x`
    : framing.aspect;
}

export function rotationBadgeLabel(
  media: VideoCameraMediaResponse,
): string | null {
  if (
    media.rotation === 90 ||
    media.rotation === 180 ||
    media.rotation === 270
  ) {
    return `Rotated ${String(media.rotation)}°`;
  }
  return null;
}

const VENDOR_LABELS: Readonly<
  Record<VideoFolderDiscoveryResponse["vendor"], string>
> = {
  riverside: "Riverside",
  zoom: "Zoom",
  squadcast: "SquadCast",
  zencastr: "Zencastr",
  unknown: "Generic",
};

export function vendorBadgeLabel(
  vendor: VideoFolderDiscoveryResponse["vendor"],
): string {
  return VENDOR_LABELS[vendor] ?? "Generic";
}

export function buildCandidateGroups(person: VideoFolderPersonResponse) {
  if (person.chapter_groups.length > 0) {
    const groups = person.chapter_groups.map((g, idx) => ({
      key: `${g.group_key}:${g.file_paths.join("|")}:${idx}`,
      label: `${g.camera_family}: ${g.file_paths.join(", ")}`,
      paths: g.file_paths,
      actionLabel: `Use ${person.speaker_label} group ${idx + 1} for import`,
    }));
    if (groups.length < 2) return groups;
    const all = {
      key: "all",
      label:
        "All of them as one camera, for a recording that was stopped and started again",
      paths: groups.flatMap((group) => group.paths),
      actionLabel: `Use all of ${person.speaker_label} for import`,
    };
    return [...groups, all];
  }
  if (person.video_paths.length > 0) {
    return [
      {
        key: `video:${person.speaker_label}`,
        label: `video: ${person.video_paths.join(", ")}`,
        paths: person.video_paths,
        actionLabel: `Use ${person.speaker_label} for import`,
      },
    ];
  }
  return [];
}

/** *text*, one path a line, with the *paths* that it doesn't have yet. */
export function addPaths(text: string, paths: readonly string[]): string {
  const lines = text.split("\n").map((line) => line.trim());
  return [...new Set([...lines, ...paths])].filter(Boolean).join("\n");
}
