import type {
  RecordExclusionResponse,
  RecordRemovedSendResponse,
} from "../../types/api.generated";
import type { KeeperClipRegion } from "../keeper/clipRegions";
import { ROOM_TONE_HELD_REASON } from "../roomToneReasons";
import type { SegmentAckRow } from "../saveStatus";

export type RecordUploadStatus = {
  server_time_ns?: number;
  session_id?: string;
  /** Present for a removed guest who may still send what came before the removal. */
  removed_send?: RecordRemovedSendResponse | null;
  segments: SegmentAckRow[];
  room_tone_status?: {
    participant_id: string;
    file_ack?: boolean;
    landed?: boolean;
    land_failed?: boolean;
    file_sha256?: string | null;
    land_conflict_reason?: string | null;
  }[];
};

export type RecordUploadAck = {
  acked: boolean;
  take_index: number;
  participant_id: string;
  segment_index: number;
  part_seq: number;
  file_ack: boolean;
  landed?: boolean;
  land_failed?: boolean;
  land_conflict_reason?: string | null;
};

export type RecordUploadPutArgs = {
  takeIndex: number;
  segmentIndex: number;
  partSeq: number;
  data: Uint8Array;
  digest: string;
  fileSha256?: string;
  final?: boolean;
  joinOffsetMs?: number;
  /** Encoder clip regions; sent with the final part only. */
  clippingRegions?: KeeperClipRegion[];
  /** Region cap was hit; sent with the final part only. */
  clippingTruncated?: boolean;
  kind?: string;
  expectedParts?: number;
  inputDevice?: string;
  signal?: AbortSignal;
};

export type RecordExclusionRequest = {
  session_id: string;
  take_index: number;
  segment_index: number;
  start_wall_ms: number;
  end_wall_ms: number;
};

export type RecordUploadTransport = {
  exclude?(
    request: RecordExclusionRequest,
    signal: AbortSignal,
  ): Promise<RecordExclusionResponse>;
  status(signal?: AbortSignal): Promise<RecordUploadStatus>;
  put(args: RecordUploadPutArgs): Promise<RecordUploadAck>;
  revokeRoomTone?(signal?: AbortSignal): Promise<void>;
};

export type MemoryLandOutcome = "landed" | "failed" | "waits" | "held";

export function memoryUploadTransport(): RecordUploadTransport & {
  failNext: boolean;
  landOutcome: MemoryLandOutcome;
  puts: number;
  joinOffsets: number[];
  /** Clip regions of every put, in order (undefined when none were sent). */
  clippingRegions: (KeeperClipRegion[] | undefined)[];
  clippingTruncated: (boolean | undefined)[];
  inputDevices: (string | undefined)[];
} {
  const acked = new Map<string, Set<number>>();
  const partLengths = new Map<string, Map<number, number>>();
  const files = new Map<
    string,
    {
      expectedParts?: number;
      complete: boolean;
      fileSha256?: string;
      byteLength: number;
    }
  >();
  const joinOffsets: number[] = [];
  const clippingRegions: (KeeperClipRegion[] | undefined)[] = [];
  const clippingTruncated: (boolean | undefined)[] = [];
  const inputDevices: (string | undefined)[] = [];
  const state = {
    failNext: false,
    puts: 0,
    landOutcome: "landed" as MemoryLandOutcome,
  };
  const key = (take: number, segment: number) => `${take}:${segment}`;
  return {
    get failNext() {
      return state.failNext;
    },
    set failNext(value: boolean) {
      state.failNext = value;
    },
    get landOutcome() {
      return state.landOutcome;
    },
    set landOutcome(value: MemoryLandOutcome) {
      state.landOutcome = value;
    },
    get puts() {
      return state.puts;
    },
    joinOffsets,
    clippingRegions,
    clippingTruncated,
    inputDevices,
    async status() {
      const segments = [...acked.entries()].map(([id, parts]) => {
        const [take, segment] = id.split(":").map(Number);
        return {
          take_index: take ?? 0,
          participant_id: "p_a",
          segment_index: segment ?? 0,
          acked_parts: [...parts].sort((a, b) => a - b),
          file_ack: files.get(id)?.complete ?? false,
          expected_parts: files.get(id)?.expectedParts ?? null,
          landed: files.get(id)?.complete ?? false,
          land_failed: false,
          file_sha256: files.get(id)?.fileSha256 ?? null,
          byte_length: files.get(id)?.byteLength ?? null,
        };
      });
      return { segments };
    },
    async put(args) {
      if (state.failNext) {
        state.failNext = false;
        throw new Error("killed");
      }
      state.puts += 1;
      joinOffsets.push(args.joinOffsetMs ?? 0);
      clippingRegions.push(args.clippingRegions);
      clippingTruncated.push(args.clippingTruncated);
      inputDevices.push(args.inputDevice);
      const id = key(args.takeIndex, args.segmentIndex);
      const parts = acked.get(id) ?? new Set<number>();
      parts.add(args.partSeq);
      acked.set(id, parts);
      const lengths = partLengths.get(id) ?? new Map<number, number>();
      lengths.set(args.partSeq, args.data.byteLength);
      partLengths.set(id, lengths);
      const byteLength =
        44 + [...lengths.values()].reduce((sum, length) => sum + length, 0);
      if (args.final) {
        files.set(id, {
          expectedParts: args.expectedParts,
          complete: true,
          fileSha256: args.fileSha256,
          byteLength,
        });
      } else if (!files.has(id)) {
        files.set(id, {
          expectedParts: undefined,
          complete: false,
          byteLength,
        });
      } else {
        const file = files.get(id);
        if (file) file.byteLength = byteLength;
      }
      return {
        acked: true,
        take_index: args.takeIndex,
        participant_id: "p_a",
        segment_index: args.segmentIndex,
        part_seq: args.partSeq,
        file_ack: args.final === true,
        landed: args.final === true && state.landOutcome === "landed",
        land_failed: args.final === true && state.landOutcome === "failed",
        ...(args.final === true && state.landOutcome === "held"
          ? { land_conflict_reason: ROOM_TONE_HELD_REASON }
          : {}),
      };
    },
    async revokeRoomTone() {
      files.clear();
      partLengths.clear();
    },
  };
}
