import { apiFetch, apiSend, recordProjectKey } from "../../api/http";
import type {
  VideoCompleteResponse,
  VideoPartUrl,
  VideoPeerPresignResponse,
  VideoPresignResponse,
  VideoStatusResponse,
} from "../../types/api.generated";
import { withAbortTimeout } from "../../utils/abortTimeout";
import type { ActiveVideoRungId } from "../keeper/videoKeeperJournal";
import { copyUploadBody } from "./params";

const CONTROL_TIMEOUT_MS = 30_000;
const STORE_TIMEOUT_MS = 2 * 60_000;

export type VideoAuth = {
  readonly participantId: string;
  readonly lease: string;
};

export type VideoCompleteBody = {
  readonly take_index: number;
  readonly segment_index: number;
  readonly sha256: string;
};

export type VideoPresignBody = {
  readonly take_index: number;
  readonly segment_index: number;
  readonly sha256?: string | null;
  readonly declared_bytes: number;
  readonly start_session_sec: number;
  readonly duration_sec: number;
  readonly rung_id: ActiveVideoRungId;
  readonly parts: readonly {
    readonly n: number;
    readonly digest_b64: string;
  }[];
};

export class VideoAuthMissingError extends Error {
  constructor() {
    super("Video upload is missing its lease");
    this.name = "VideoAuthMissingError";
  }
}

export class VideoPartRefusedError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`Video part upload refused (${String(status)})`);
    this.name = "VideoPartRefusedError";
    this.status = status;
  }
}

/**
 * What video for the host's page waits for: a page that takes it, a connection
 * between the two computers that isn't relayed, or a room key to seal it with.
 */
export type DirectHoldReason = "no_bucket" | "no_direct" | "no_key";

export class VideoHeldError extends Error {
  readonly reason: DirectHoldReason;

  constructor(reason: DirectHoldReason) {
    super(`Video for the host waits (${reason})`);
    this.name = "VideoHeldError";
    this.reason = reason;
  }
}

/** Where the parts go: into the bucket, or over the direct connection to the host's page. */
export type VideoPresignAnswer =
  VideoPresignResponse | VideoPeerPresignResponse;

/** Sends one part over the direct connection to the host's page; resolves once the host's server holds it. */
export type SendVideoPart = (
  ticket: string,
  bytes: Uint8Array,
  timeoutMs: number,
  signal: AbortSignal,
) => Promise<void>;

export type VideoTransport = {
  presign(
    body: VideoPresignBody,
    signal: AbortSignal,
  ): Promise<VideoPresignAnswer>;
  putPart(
    part: VideoPartUrl,
    bytes: Uint8Array,
    timeoutMs: number,
    signal: AbortSignal,
  ): Promise<void>;
  /** Absent where there can be no direct connection, as for a guest no longer in the room. */
  readonly sendPart?: SendVideoPart;
  complete(
    body: VideoCompleteBody,
    signal: AbortSignal,
  ): Promise<VideoCompleteResponse>;
  status(signal: AbortSignal): Promise<VideoStatusResponse>;
};

export function guestVideoTransport(
  token: string,
  readAuth: () => VideoAuth | null,
  sendPart?: SendVideoPart,
): VideoTransport {
  const key = recordProjectKey(token);

  const control = async <T>(
    path: string,
    body: VideoPresignBody | VideoCompleteBody | null,
    signal: AbortSignal,
  ): Promise<T> => {
    const auth = readAuth();
    if (!auth) throw new VideoAuthMissingError();
    const headers = {
      "X-Record-Participant": auth.participantId,
      "X-Record-Lease": auth.lease,
    };
    return withAbortTimeout(
      CONTROL_TIMEOUT_MS,
      "The host didn't answer the video upload.",
      async (timed) => {
        const res = await apiFetch(
          key,
          { guest: `/video/segments${path}` },
          body
            ? {
                method: "POST",
                headers: { "Content-Type": "application/json", ...headers },
                body: JSON.stringify(body),
                signal: timed,
              }
            : { headers, signal: timed },
        );
        return (await res.json()) as T;
      },
      signal,
    );
  };

  return {
    sendPart,
    presign: (body, signal) => {
      const wire: VideoPresignBody =
        body.sha256 == null
          ? (() => {
              const { sha256: _omitted, ...rest } = body;
              return rest;
            })()
          : body;
      return control<VideoPresignAnswer>("/presign", wire, signal);
    },
    status: (signal) => control<VideoStatusResponse>("", null, signal),
    complete: (body, signal) =>
      control<VideoCompleteResponse>("/complete", body, signal),
    putPart: (part, bytes, timeoutMs, signal) =>
      withAbortTimeout(
        timeoutMs,
        "The video part upload took too long.",
        async (timed) => {
          const res = await apiSend(
            key,
            { url: part.url },
            {
              method: "PUT",
              body: copyUploadBody(bytes),
              credentials: "omit",
              headers: part.headers,
              signal: timed,
            },
          ).catch(() => {
            throw new Error("Video part upload failed");
          });
          if (res.ok) return;
          const { status } = res;
          if (status >= 400 && status < 500 && ![408, 429].includes(status)) {
            throw new VideoPartRefusedError(status);
          }
          throw new Error(`Video part upload failed (${String(status)})`);
        },
        signal,
      ),
  };
}

/** The host's page puts a part it got from a guest into its own server; the bytes go as they are, not copied. */
export async function storeVideoPart(
  projectPath: string,
  ticket: string,
  bytes: Uint8Array<ArrayBuffer>,
  signal: AbortSignal,
): Promise<void> {
  await withAbortTimeout(
    STORE_TIMEOUT_MS,
    "Saving the video part took too long.",
    (timed) =>
      apiFetch(
        projectPath,
        {
          host: `/api/record/video/part?path=${encodeURIComponent(projectPath)}`,
        },
        {
          method: "PUT",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Record-Video-Ticket": ticket,
          },
          body: bytes,
          signal: timed,
        },
      ),
    signal,
  );
}
