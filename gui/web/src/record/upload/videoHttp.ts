import { apiFetch, apiSend, recordProjectKey } from "../../api/http";
import type {
  VideoCompleteResponse,
  VideoPartUrl,
  VideoPresignResponse,
  VideoStatusResponse,
} from "../../types/api.generated";
import { withAbortTimeout } from "../../utils/abortTimeout";
import type { ActiveVideoRungId } from "../keeper/videoKeeperJournal";
import { copyUploadBody } from "./params";

const CONTROL_TIMEOUT_MS = 30_000;

export type VideoAuth = {
  readonly participantId: string;
  readonly lease: string;
};

export type VideoCompleteBody = {
  readonly take_index: number;
  readonly segment_index: number;
  readonly sha256: string;
};

export type VideoPresignBody = VideoCompleteBody & {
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

export type VideoTransport = {
  presign(
    body: VideoPresignBody,
    signal: AbortSignal,
  ): Promise<VideoPresignResponse>;
  putPart(
    part: VideoPartUrl,
    bytes: Uint8Array,
    timeoutMs: number,
    signal: AbortSignal,
  ): Promise<void>;
  complete(
    body: VideoCompleteBody,
    signal: AbortSignal,
  ): Promise<VideoCompleteResponse>;
  status(signal: AbortSignal): Promise<VideoStatusResponse>;
};

export function guestVideoTransport(
  token: string,
  readAuth: () => VideoAuth | null,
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
    presign: (body, signal) =>
      control<VideoPresignResponse>("/presign", body, signal),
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
