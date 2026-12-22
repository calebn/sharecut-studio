import type { SegmentAckRow } from "../record/saveStatus";
import type { LocalKeeper } from "../record/upload/useLocalKeeper";
import type { RecordUploadProgress } from "../record/upload/useRecordUpload";
import { recordParticipant, recordSnapshot } from "./fixtures";

export const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
export const me = recordParticipant({
  participant_id: "p_g",
  display_name: "Bo",
  consented: true,
});
export const other = recordParticipant({
  participant_id: "p_o",
  display_name: "Cy",
});

export const upload = (over: Partial<RecordUploadProgress> = {}) =>
  ({
    acked: 0,
    total: 0,
    fileAck: false,
    takes: new Map(),
    uploading: false,
    pending: false,
    error: null,
    outage: {},
    retrying: false,
    remote: [],
    ...over,
  }) as RecordUploadProgress;

export const held = (
  takes: [number, number][],
  options: { settled?: boolean } = {},
): LocalKeeper => ({
  kind: "read",
  found: takes.length > 0,
  settled: options.settled ?? true,
  takes: new Map(
    takes.map(([take, segments]) => [
      take,
      { segments, spans: [], unsent: true },
    ]),
  ),
});

export const acked = (
  takes: [number, number][],
  over: Partial<RecordUploadProgress> = {},
) =>
  upload({
    fileAck: true,
    total: 1,
    acked: 1,
    takes: new Map(
      takes.map(([take, segments]) => [
        take,
        { segments, acked: true, landed: false },
      ]),
    ),
    ...over,
  });

export const stopped = (taken: string[] = ["p_g"], takeIndex = 0) =>
  recordSnapshot({
    state: "stopped",
    take_index: takeIndex,
    takes: Array.from({ length: takeIndex + 1 }, (_, index) => ({
      take_index: index,
      consented_participant_ids: taken,
    })) as never,
    participants: [host, me, other],
  });

export const ROW_PCM_MS = (ms: number) => 44 + 96 * ms;

export const remoteRow = (
  take: number,
  over: Partial<SegmentAckRow> = {},
): SegmentAckRow => ({
  participant_id: "p_g",
  acked_parts: [],
  take_index: take,
  segment_index: 0,
  file_ack: true,
  byte_length: ROW_PCM_MS(60_000),
  join_offset_ms: 0,
  ...over,
});
