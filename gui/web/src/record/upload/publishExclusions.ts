import { withAbortTimeout } from "../../utils/abortTimeout";
import { ApiError } from "../../utils/apiError";
import { type Exclusion, exclusionAt } from "../keeper/exclusion";
import { type ByteSink, keeperSegmentPaths } from "../keeper/store";
import type { RecordRecoveryTake } from "../recordBootstrap";
import type { SegmentAckRow } from "../saveStatus";
import { type TakeState, UPLOAD_NO_ANSWER_COPY } from "../types";
import { readStatus } from "./outage";
import { findRemoteRow, remoteSavePhase } from "./recoveryRows";
import type { RunRecoveryUploadPassArgs } from "./runRecoveryUploadPass";
import type { RecordUploadTransport } from "./transport";

const UNSUPPORTED =
  "The host can't confirm which segments are outside the recording.";

async function confirm(
  marker: Exclusion,
  transport: RecordUploadTransport,
  cancel: AbortSignal,
  confirmed: Set<string>,
): Promise<void> {
  cancel.throwIfAborted();
  const exclude = transport.exclude?.bind(transport);
  if (!exclude) throw new Error(UNSUPPORTED);
  const request = {
    session_id: marker.sessionId,
    take_index: marker.takeIndex,
    segment_index: marker.segmentIndex,
    start_wall_ms: marker.start_wall_ms,
    end_wall_ms: marker.end_wall_ms,
  };
  const key = JSON.stringify(request);
  if (confirmed.has(key)) return;
  const result = await withAbortTimeout(
    10000,
    UPLOAD_NO_ANSWER_COPY,
    (signal) => exclude(request, signal),
    cancel,
  );
  if (result?.excluded !== true) throw new TypeError(UPLOAD_NO_ANSWER_COPY);
  confirmed.add(key);
}

// Keep the marker on disk. A new lease or a recovery link can replay it
// if the host recorded the outcome but its reply never reached this page.
export async function publishExclusions(
  markers: readonly Exclusion[],
  takes: readonly TakeState[] | undefined,
  transport: RecordUploadTransport,
  confirmed: Set<string>,
  cancel: AbortSignal,
) {
  for (const marker of markers) {
    const take = takes?.find((entry) => entry.take_index === marker.takeIndex);
    if (!take || take.stopped_wall_ms == null || take.discarded) continue;
    if (
      take.excluded_segments?.[marker.participantId]?.includes(
        marker.segmentIndex,
      )
    )
      continue;
    if (!take.excluded_segments) throw new Error(UNSUPPORTED);
    await confirm(marker, transport, cancel, confirmed);
  }
}

// The recovery link's bootstrap is a snapshot, so count this pass's
// confirmations locally without modifying a shared bootstrap object.
export async function confirmRecoveryInventory(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  initialRows: readonly SegmentAckRow[],
) {
  let rows = initialRows;
  const { session_id, participant_id, takes } = ctx.bootstrap;
  const updated = new Map<number, RecordRecoveryTake>();
  for await (const { takeIndex, segmentIndex, wavPath } of keeperSegmentPaths(
    sink,
    session_id,
    participant_id,
    ctx.bootstrapMaxTake,
  )) {
    const take =
      updated.get(takeIndex) ??
      takes.find((entry) => entry.take_index === takeIndex);
    if (
      !take ||
      take.stopped_wall_ms == null ||
      ctx.discardedTakes.has(takeIndex) ||
      take.excluded_segments?.includes(segmentIndex)
    )
      continue;
    if (findRemoteRow(rows, takeIndex, segmentIndex, participant_id)) continue;
    const marker = await exclusionAt(sink, wavPath);
    if (!marker) continue;
    if (!Array.isArray(take.excluded_segments)) throw new Error(UNSUPPORTED);
    try {
      await confirm(
        marker,
        ctx.transport,
        ctx.abortSignal,
        ctx.confirmedExclusions,
      );
    } catch (error) {
      if (
        !(error instanceof ApiError) ||
        error.code !== "record_upload_refused"
      )
        throw error;
      // A real upload can win the race between status and exclusion.
      rows = (await readStatus(ctx.transport, ctx.abortSignal)).segments;
      if (!findRemoteRow(rows, takeIndex, segmentIndex, participant_id))
        throw new Error(UNSUPPORTED);
      ctx.onFetchedRows(rows);
      continue;
    }
    updated.set(takeIndex, {
      ...take,
      owed_segments: Math.max(take.owed_segments ?? 0, segmentIndex + 1),
      excluded_segments: [...take.excluded_segments, segmentIndex],
    });
  }
  return remoteSavePhase(
    takes.map((take) => updated.get(take.take_index) ?? take),
    rows,
    participant_id,
  );
}
