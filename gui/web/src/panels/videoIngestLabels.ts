import type {
  VideoCameraMediaResponse,
  VideoCameraResponse,
  VideoFolderDiscoveryResponse,
  VideoFolderPersonResponse,
} from "../api";
import type { FolderCamera } from "../hooks/videoIngestModel";
import type { ProgramFramingView } from "../types/project.generated";
import { plural } from "../utils/format";
import { formatTimeShort } from "../utils/time";
import type { VideoIngestTrackOption } from "../video/videoIngestTracks";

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
  if (media.outside_project) {
    parts.push("outside the project");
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

/** Where the camera's clock puts a file that waits for someone to take that place, or null. */
export function proposedPlaceLine(
  media: VideoCameraMediaResponse,
): string | null {
  if (!media.proposed) return null;
  const start = media.proposed.starts_at_sec;
  const at =
    start <= -0.5
      ? `${formatTimeShort(-start)} before the recording`
      : `at ${formatTimeShort(start)} of the recording`;
  return `The camera's clock suggests that this file starts ${at}. After you use this place, check the lips or a clap in Monitor.`;
}

/** A camera's crops, such as "16:9 whole, 9:16 1.40x". */
export function framingBadgeLabel(
  crops: readonly ProgramFramingView[],
): string | null {
  const named = crops.map(({ aspect, zoom, whole }) =>
    whole
      ? `${aspect} whole`
      : zoom > 1.005
        ? `${aspect} ${zoom.toFixed(2)}x`
        : aspect,
  );
  return named.join(", ") || null;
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
  Record<VideoFolderDiscoveryResponse["vendor"], string | null>
> = {
  riverside: "Riverside",
  zoom: "Zoom",
  squadcast: "SquadCast",
  zencastr: "Zencastr",
  unknown: null,
};

/** The app that a scanned folder comes from, or null where nobody can tell. */
export function vendorBadgeLabel(
  vendor: VideoFolderDiscoveryResponse["vendor"],
): string | null {
  return VENDOR_LABELS[vendor] ?? null;
}

/** What a scan read, and what of it is not used. */
export function scanSummary(found: VideoFolderDiscoveryResponse): string {
  const { people, scanned_files: files, unmatched_paths: rest } = found;
  return [
    `Scanned ${files} ${plural(files, "file")} (${people.length} ${plural(people.length, "speaker")}).`,
    rest.length > 0 &&
      `${rest.length} ${rest.length === 1 ? "file doesn't" : "files don't"} match anyone.`,
    found.truncated &&
      "Only part of this folder was read. Choose a smaller one.",
  ]
    .filter(Boolean)
    .join(" ");
}

const fileKey = (path: string, size: number) =>
  `${path.split(/[\\/]/).at(-1)}:${size}`;

/** Tells, by name and size, whether a file of a scanned folder is in a camera of the show. */
export function filesInShow(
  cameras: readonly VideoCameraResponse[],
): (path: string, size: number) => boolean {
  const held = new Set(
    cameras.flatMap((camera) =>
      camera.media.map((media) =>
        fileKey(media.label ?? "", media.size_bytes ?? -1),
      ),
    ),
  );
  return (path, size) => held.has(fileKey(path, size));
}

/** The recordings of a person, each to be used for an import, and all of them as one camera. */
export function buildCandidateGroups(
  person: VideoFolderPersonResponse,
  inShow: ReturnType<typeof filesInShow>,
) {
  const several = person.chapter_groups.length > 1;
  const groups = person.chapter_groups.map((g, idx) => ({
    key: `${g.group_key}:${g.file_paths.join("|")}:${idx}`,
    label: g.file_paths.join(", "),
    paths: g.file_paths,
    actionLabel: `Use for import: ${person.speaker_label}, recording ${idx + 1}`,
    inShow: g.file_paths.every((path, at) =>
      inShow(path, g.file_sizes[at] ?? -1),
    ),
  }));
  if (!several || groups.some((group) => group.inShow)) return groups;
  const all = {
    key: "all",
    label:
      "All of them as one camera, for a recording that was stopped and started again",
    paths: groups.flatMap((group) => group.paths),
    actionLabel: `Use for import: all of ${person.speaker_label}`,
    inShow: false,
  };
  return [...groups, all];
}

/** Whether somebody of a scanned folder who has no track can get one from their video's sound. */
export function canBeNewPerson(person: VideoFolderPersonResponse): boolean {
  return !person.suggested_track_id && !person.new_person_refusal;
}

/** What pressing the button for everyone of a scanned folder would do, before a check. */
export function everyoneLine(cameras: readonly FolderCamera[]): string {
  const labels = (isNew: boolean) =>
    cameras
      .filter(({ followsTrackId }) => (followsTrackId === null) === isNew)
      .map(({ label }) => label)
      .join(", ");
  return [
    labels(false) &&
      `${labels(false)}: one camera each, following their own track.`,
    labels(true) &&
      `New in the show, with the sound of their files: ${labels(true)}.`,
  ]
    .filter(Boolean)
    .join(" ");
}

/**
 * The people of a scanned folder whose camera needs no choice: one recording that isn't in
 * the show yet, and a track of their own to follow or none at all.
 */
export function folderCameras(
  people: readonly VideoFolderPersonResponse[],
  cameras: readonly VideoCameraResponse[],
  tracks: readonly VideoIngestTrackOption[],
): readonly FolderCamera[] {
  const inShow = filesInShow(cameras);
  const withVideo = people.filter((person) => person.chapter_groups.length > 0);
  return withVideo.flatMap((person) => {
    const [only, ...more] = buildCandidateGroups(person, inShow);
    const track = tracks.find(({ id }) => id === person.suggested_track_id);
    // Two people can match one track, one by its speaker and one by its label.
    const shared = withVideo.some(
      (other) => other !== person && other.suggested_track_id === track?.id,
    );
    const clear = track ? !shared : canBeNewPerson(person);
    return only && more.length === 0 && clear && !only.inShow
      ? [
          {
            sourcePaths: only.paths,
            label: person.speaker_label,
            followsTrackId: track?.id ?? null,
          },
        ]
      : [];
  });
}

/** *text*, one path a line, with the *paths* that it doesn't have yet. */
export function addPaths(text: string, paths: readonly string[]): string {
  const lines = text.split("\n").map((line) => line.trim());
  return [...new Set([...lines, ...paths])].filter(Boolean).join("\n");
}
