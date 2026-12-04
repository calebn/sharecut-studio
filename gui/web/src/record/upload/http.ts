import { apiFetch, NETWORK_ERROR_CODE, recordProjectKey } from "../../api/http";
import { ApiError, isPermanentRejection } from "../../utils/apiError";
import { copyUploadBody, recordUploadSearchParams } from "./params";
import type {
  RecordUploadAck,
  RecordUploadStatus,
  RecordUploadTransport,
} from "./transport";

function headers(participantId: string, lease?: string): HeadersInit {
  return lease
    ? {
        "X-Record-Participant": participantId,
        "X-Record-Lease": lease,
      }
    : {
        "X-Record-Participant": participantId,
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
  return {
    async status(signal) {
      const res = await apiFetch(
        key,
        { guest: "/upload" },
        { headers: headers(participantId, lease), signal },
      );
      return res.json() as Promise<RecordUploadStatus>;
    },
    async put(args) {
      const q = recordUploadSearchParams(args);
      const res = await apiFetch(
        key,
        { guest: `/upload?${q}` },
        {
          method: "POST",
          headers: headers(participantId, lease),
          body: copyUploadBody(args.data),
          signal: args.signal,
        },
      );
      return res.json() as Promise<RecordUploadAck>;
    },
    async revokeRoomTone(signal) {
      const q = new URLSearchParams({ kind: "room_tone" });
      await apiFetch(
        key,
        { guest: `/upload?${q}` },
        { method: "DELETE", headers: headers(participantId, lease), signal },
      );
    },
  };
}
