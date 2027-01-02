import {
  apiFetch,
  apiSend,
  NETWORK_ERROR_CODE,
  recordProjectKey,
} from "../../api/http";
import type { RecordUploadPresignResponse } from "../../types/api.generated";
import {
  ApiError,
  isAbortError,
  isPermanentRejection,
} from "../../utils/apiError";
import { serializeClipRegions } from "../keeper/clipRegions";
import { captureNow, observeStatus } from "../keeper/receipt";
import { copyUploadBody, recordUploadSearchParams } from "./params";
import type {
  RecordUploadAck,
  RecordUploadPutArgs,
  RecordUploadStatus,
  RecordUploadTransport,
} from "./transport";

const DIRECT_COMMIT_FALLBACK_CODES = new Set([
  "record_upload_object_missing",
  "direct_upload_unavailable",
]);

function headers(
  participantId: string,
  lease?: string,
): Record<string, string> {
  return lease
    ? {
        "X-Record-Participant": participantId,
        "X-Record-Lease": lease,
      }
    : {
        "X-Record-Participant": participantId,
      };
}

function isAbort(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted || isAbortError(error)) {
    return true;
  }
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

function abortError(signal?: AbortSignal): DOMException | Error {
  if (signal?.reason !== undefined && isAbortError(signal.reason)) {
    return signal.reason;
  }
  return new DOMException("Aborted", "AbortError");
}

function buildCommitPayload(
  objectKey: string,
  args: RecordUploadPutArgs,
): Record<string, unknown> {
  const hasClipping = Boolean(
    args.clippingRegions && args.clippingRegions.length > 0,
  );
  return {
    object_key: objectKey,
    take_index: args.takeIndex,
    segment_index: args.segmentIndex,
    part_seq: args.partSeq,
    sha256: args.digest,
    final: Boolean(args.final),
    ...(args.fileSha256 ? { file_sha256: args.fileSha256 } : {}),
    ...(args.expectedParts != null
      ? { expected_parts: args.expectedParts }
      : {}),
    ...(args.joinOffsetMs != null ? { join_offset_ms: args.joinOffsetMs } : {}),
    ...(hasClipping && args.clippingRegions
      ? {
          clipping: serializeClipRegions(args.clippingRegions),
          clipping_truncated: Boolean(args.clippingTruncated),
        }
      : {}),
    ...(args.kind ? { kind: args.kind } : {}),
    ...(args.inputDevice ? { input_device: args.inputDevice } : {}),
  };
}

/** True when a recovery request failed because the host is offline or unreachable. */
export function isHostOfflineError(error: unknown): boolean {
  if (error instanceof ApiError) {
    return (
      error.code === NETWORK_ERROR_CODE ||
      error.status === 502 ||
      error.status === 503 ||
      error.status === 504
    );
  }
  return error instanceof TypeError;
}

export function isTransientUploadFailure(error: unknown): boolean {
  return (
    isHostOfflineError(error) ||
    isAbortError(error) ||
    (error instanceof DOMException && error.name === "TimeoutError")
  );
}

/**
 * True when the host refused this file alone, so the other files are still worth
 * sending.
 */
export function isSegmentRefusal(error: unknown): boolean {
  return (
    isPermanentRejection(error) &&
    !isRemovedRefusal(error) &&
    !(error instanceof ApiError && error.code === "invalid_lease")
  );
}

/** The host threw this take away: nothing is owed for it, so this is no failure. */
export function isDiscardedRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.code === "take_discarded";
}

/** The host removed this guest and accepts no more recordings from them. */
export function isRemovedRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.code === "record_removed_refused";
}

/** True when the server permanently rejected the recovery token or participant. */
export function isPermanentUploadRefusal(error: unknown): boolean {
  return isPermanentRejection(error);
}

export function guestRecordUploadTransport(
  token: string,
  participantId: string,
  lease?: string,
): RecordUploadTransport {
  const key = recordProjectKey(token);
  const authHeaders = headers(participantId, lease);
  let directStalled = false;
  return {
    async status(signal) {
      const sent = captureNow();
      const res = await apiFetch(
        key,
        { guest: "/upload" },
        { headers: authHeaders, signal, cache: "no-store" },
      );
      const status: RecordUploadStatus = await res.json();
      observeStatus(status, sent);
      return status;
    },
    async exclude(request, signal) {
      const res = await apiFetch(
        key,
        { guest: "/upload/exclude" },
        {
          method: "POST",
          headers: { ...authHeaders, "Content-Type": "application/json" },
          body: JSON.stringify(request),
          signal,
        },
      );
      return res.json();
    },
    async put(args) {
      const relayPut = async (): Promise<RecordUploadAck> => {
        if (args.signal?.aborted) {
          throw abortError(args.signal);
        }
        const q = recordUploadSearchParams(args);
        const res = await apiFetch(
          key,
          { guest: `/upload?${q}` },
          {
            method: "POST",
            headers: authHeaders,
            body: copyUploadBody(args.data),
            signal: args.signal,
          },
        );
        return res.json() as Promise<RecordUploadAck>;
      };

      if (args.signal?.aborted) {
        throw abortError(args.signal);
      }
      if (directStalled) {
        return relayPut();
      }

      const presignRes = await apiFetch(
        key,
        { guest: "/upload/presign" },
        {
          method: "POST",
          headers: { ...authHeaders, "Content-Type": "application/json" },
          body: JSON.stringify({
            take_index: args.takeIndex,
            segment_index: args.segmentIndex,
            part_seq: args.partSeq,
            byte_length: args.data.byteLength,
            sha256: args.digest,
            ...(args.kind ? { kind: args.kind } : {}),
          }),
          signal: args.signal,
        },
      );
      const presign = (await presignRes.json()) as RecordUploadPresignResponse;
      if (
        presign.mode !== "direct" ||
        typeof presign.url !== "string" ||
        !presign.url ||
        typeof presign.object_key !== "string" ||
        !presign.object_key
      ) {
        return relayPut();
      }

      if (args.signal?.aborted) {
        throw abortError(args.signal);
      }

      let putRes: Response;
      try {
        putRes = await apiSend(
          key,
          { url: presign.url },
          {
            method: "PUT",
            credentials: "omit",
            headers: presign.headers ?? {
              "Content-Type": "application/octet-stream",
            },
            body: copyUploadBody(args.data),
            signal: args.signal,
          },
        );
      } catch (error) {
        if (isAbort(error, args.signal)) {
          directStalled = args.signal?.reason?.name === "TimeoutError";
          throw error;
        }
        return relayPut();
      }

      if (!putRes.ok) {
        if (args.signal?.aborted) {
          throw abortError(args.signal);
        }
        return relayPut();
      }

      if (args.signal?.aborted) {
        throw abortError(args.signal);
      }

      try {
        const commitRes = await apiFetch(
          key,
          { guest: "/upload/commit" },
          {
            method: "POST",
            headers: { ...authHeaders, "Content-Type": "application/json" },
            body: JSON.stringify(buildCommitPayload(presign.object_key, args)),
            signal: args.signal,
          },
        );
        return commitRes.json() as Promise<RecordUploadAck>;
      } catch (error) {
        if (
          error instanceof ApiError &&
          error.code !== null &&
          DIRECT_COMMIT_FALLBACK_CODES.has(error.code)
        ) {
          return relayPut();
        }
        throw error;
      }
    },
    async revokeRoomTone(signal) {
      const q = new URLSearchParams({ kind: "room_tone" });
      await apiFetch(
        key,
        { guest: `/upload?${q}` },
        { method: "DELETE", headers: authHeaders, signal },
      );
    },
  };
}
