import type {
  GuestVideoUploader,
  SegmentUpload,
  UploadSource,
  VideoSegmentUploadHandler,
} from "../record/upload/videoSegmentUpload";
import type { VideoSegmentStatus } from "../types/api.generated";

export function testUploader(
  handler: VideoSegmentUploadHandler,
  overrides: Partial<NonNullable<GuestVideoUploader>> = {},
): NonNullable<GuestVideoUploader> {
  return {
    handler,
    retryNow: () => undefined,
    status: async () => ({ segments: [] }),
    report: () => undefined,
    wakeKey: null,
    ...overrides,
  };
}

export function scriptedUpload(
  step: SegmentUpload["step"],
  storedBytes: () => number = () => 0,
): SegmentUpload {
  return { step, storedBytes };
}

export function videoSource(
  take: number,
  segment: number,
  overrides: Partial<UploadSource["segment"]> = {},
  durable = true,
): UploadSource {
  return {
    segment: {
      v: 1,
      take,
      segment,
      rung: "1080p30",
      startSec: 0,
      bytes: 8,
      durationSec: 2,
      sha256: "a".repeat(64),
      ...overrides,
    },
    read: async (start, end) => new Uint8Array(end - start),
    durable,
  };
}

export function statusRow(
  source: UploadSource,
  state: string,
  sha = source.segment.sha256,
): VideoSegmentStatus {
  return {
    take_index: source.segment.take,
    segment_index: source.segment.segment,
    state,
    file_ack: false,
    landed: state === "landed",
    land_failed: false,
    reason: null,
    file_sha256: sha,
    byte_length: source.segment.bytes,
    kept: state === "landed",
    on_host: ["staged", "landed", "land_failed"].includes(state),
  };
}

export function sendCounts(
  view: { readonly entries: readonly { readonly state: string }[] } | null,
) {
  const count = (...states: string[]) =>
    view?.entries.filter((entry) => states.includes(entry.state)).length ?? 0;
  return { uploaded: count("sent"), failed: count("held", "stopped") };
}
