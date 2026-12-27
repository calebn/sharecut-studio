import { apiFetch, HOST_KEY } from "../api";
import type {
  HostVideoOpenedResponse,
  HostVideoStatusResponse,
} from "../types/api.generated";
import { withAbortTimeout } from "../utils/abortTimeout";
import type { ActiveVideoRungId } from "./keeper/videoKeeperJournal";

type OpenBody = {
  readonly take_index: number;
  readonly start_session_sec: number;
  readonly rung_id: ActiveVideoRungId;
};

export type HostVideoEnd = {
  readonly byte_length: number;
  readonly duration_sec: number;
};

const TIMEOUT_MS = 30_000;
const STATUS_TIMEOUT_MS = 3000;

export type HostVideoHttp = {
  /** Starts a segment of a take and gives its number. */
  open(body: OpenBody): Promise<number>;
  append(
    take: number,
    segment: number,
    offset: number,
    bytes: Uint8Array,
  ): Promise<void>;
  finish(take: number, segment: number, body: HostVideoEnd): Promise<void>;
  status(): Promise<HostVideoStatusResponse>;
};

/** The host's own camera video of one session, into the project on this computer (#6042). */
export function hostVideoHttp(
  projectPath: string,
  sessionId: string,
): HostVideoHttp {
  const query = `?path=${encodeURIComponent(projectPath)}`;
  function send<T>(
    tail: string,
    init: RequestInit,
    ms = TIMEOUT_MS,
  ): Promise<T> {
    return withAbortTimeout(ms, "ShareCut didn't answer.", async (signal) => {
      const host = `/api/record/sessions/${encodeURIComponent(sessionId)}/host-video${tail}`;
      const res = await apiFetch(
        HOST_KEY,
        { host },
        { ...init, signal, cache: "no-store" },
      );
      return (await res.json()) as T;
    });
  }
  function post<T>(tail: string, body: unknown): Promise<T> {
    return send(tail + query, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }
  const at = (take: number, segment: number) =>
    `/${String(take)}/${String(segment)}`;
  return {
    open: async (body) =>
      (await post<HostVideoOpenedResponse>("", body)).segment_index,
    append: async (take, segment, offset, bytes) => {
      await send(`${at(take, segment)}${query}&offset=${String(offset)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/octet-stream" },
        body: bytes as Uint8Array<ArrayBuffer>,
      });
    },
    finish: async (take, segment, body) => {
      await post(`${at(take, segment)}/finish`, body);
    },
    status: () => send(query, {}, STATUS_TIMEOUT_MS),
  };
}
