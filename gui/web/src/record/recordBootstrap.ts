import { apiFetch, NETWORK_ERROR_CODE, recordProjectKey } from "../api/http";
import {
  ApiError,
  isAbortError,
  isPermanentRejection,
} from "../utils/apiError";
import type { PauseEntry } from "./types";
import type { RecordUploadStatus } from "./upload/transport";

export type RecordLiveBootstrap = {
  mode: "record";
  kind: "record";
  token: string;
  role: string | null;
  session_id: string | null;
  capabilities: string[];
  episode: { name: string };
  // Older hosts send no live_media: their rooms are always browser to browser ("mesh").
  room: {
    recorded_cap: number;
    producer_cap: number;
    live_media?: "mesh" | "sfu";
  };
  build: { capture: boolean; monitor: boolean; upload: boolean };
  expires_at: string | null;
  ice_servers?: RTCIceServer[];
  /** Time left on the relay credentials when the host answered. */
  ice_expires_in_ms?: number | null;
  /** When they expire by this device's clock, set as the answer arrived. */
  iceExpiresAtMs?: number;
  video_enabled?: boolean;
};

export type RecordRecoveryTake = {
  take_index: number;
  recording_ms: number;
  stopped_wall_ms: number | null;
  owed_segments?: number;
  session_start_wall_ms?: number;
  pauses?: PauseEntry[];
  excluded_segments?: number[];
  /** Active take time before this person consented; null when it can't be told. */
  consent_lead_ms?: number | null;
  /** Recording-clock spans of this take the person had declined, which owe no audio. */
  declined_spans?: { start_ms: number; duration_ms: number }[];
};

export type RecordRecoveryBootstrap = {
  mode: "record_recovery";
  kind: "record";
  token: string;
  role: "recovery";
  session_id: string;
  participant_id: string;
  participant_name: string;
  capabilities: string[];
  episode: { name: string };
  build: { capture: false; monitor: false; upload: true };
  takes: RecordRecoveryTake[];
  uploads: RecordUploadStatus;
  expires_at: string | null;
  /** Upload service this page may use. Absent means off. */
  inbox?: { broker_origin: string };
};

export type RecordBootstrap = RecordLiveBootstrap | RecordRecoveryBootstrap;

export function isRecordRecoveryBootstrap(
  bootstrap: RecordBootstrap | null | undefined,
): bootstrap is RecordRecoveryBootstrap {
  return bootstrap?.mode === "record_recovery";
}

/** Why `/rec/<token>` did not open. Carries no error text. */
export type BootFailure = "not-found" | "network" | "server";

export type BootOutcome =
  | { bootstrap: RecordBootstrap; failure: null }
  | { bootstrap: null; failure: BootFailure };

function withIceDeadline(bootstrap: RecordBootstrap): RecordBootstrap {
  if (
    isRecordRecoveryBootstrap(bootstrap) ||
    bootstrap.ice_expires_in_ms == null
  )
    return bootstrap;
  return {
    ...bootstrap,
    iceExpiresAtMs: Date.now() + bootstrap.ice_expires_in_ms,
  };
}

/** Rejects only on abort. Every other failure comes back as a `BootFailure`. */
export async function loadRecordBootstrap(
  token: string,
  signal?: AbortSignal,
): Promise<BootOutcome> {
  let res: Response;
  try {
    res = await apiFetch(
      recordProjectKey(token),
      { guest: "/bootstrap" },
      { signal },
    );
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    return { bootstrap: null, failure: failureOf(error) };
  }
  try {
    return {
      bootstrap: withIceDeadline((await res.json()) as RecordBootstrap),
      failure: null,
    };
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    return { bootstrap: null, failure: "network" };
  }
}

function failureOf(error: unknown): BootFailure {
  if (error instanceof ApiError && error.code === NETWORK_ERROR_CODE) {
    return "network";
  }
  return isPermanentRejection(error) ? "not-found" : "server";
}
