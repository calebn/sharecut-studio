import type { ProxyManifest, ProxyManifestMode } from "../audio/proxyMath";
import { getSessionToken } from "../sessionAuth";
import {
  isShareProjectKey,
  reviewApiBase,
  shareTokenFromKey,
} from "../shareMode";
import type {
  SessionMeta,
  SessionState,
  ViewerSessionSnapshot,
} from "../types/session";
import {
  ApiError,
  ERROR_CODE_HEADER,
  PAUSED_VIEW_UNAVAILABLE_CODE,
  PROXY_ARTIFACT_DAMAGED_CODE,
  readApiFailure,
  SOURCE_CANCELLED_CODE,
  SOURCE_RELEASED_CODE,
} from "../utils/apiError";
import {
  PAUSED_WITHOUT_SOUND,
  RELEASED_AUDIO_ASK_HOST,
  RELEASED_AUDIO_FETCH_CANCELLED,
  RELEASED_AUDIO_PRESS_PLAY,
} from "../utils/audioErrorLabel";
import { apiFetch, apiSend } from "./http";

/**
 * ``playId`` names one Play press. A guest's 503 resends repeat the same URL, so
 * the server can tell them from a new press after the link's own cancel.
 */
export async function loadProxyManifest(
  projectPath: string,
  mode: ProxyManifestMode = "edited",
  restore = false,
  playId?: string,
): Promise<ProxyManifest | null> {
  if (isShareProjectKey(projectPath)) {
    if (!shareTokenFromKey(projectPath)) {
      return null;
    }
    const asked = new URLSearchParams();
    if (restore) asked.set("restore", "true");
    if (restore && playId) asked.set("play", playId);
    const query = asked.toString();
    const res = await apiSend(projectPath, {
      guest: `/daw/proxy/manifest${query ? `?${query}` : ""}`,
    });
    if (!res.ok) {
      const code = res.headers.get(ERROR_CODE_HEADER);
      if (code === PROXY_ARTIFACT_DAMAGED_CODE) throw await readApiFailure(res);
      if (code === PAUSED_VIEW_UNAVAILABLE_CODE)
        throw new ApiError(PAUSED_WITHOUT_SOUND, code, res.status);
      if (code === SOURCE_CANCELLED_CODE)
        throw new ApiError(RELEASED_AUDIO_FETCH_CANCELLED, code, res.status);
      if (code !== SOURCE_RELEASED_CODE) return null;
      throw new ApiError(
        restore ? RELEASED_AUDIO_ASK_HOST : RELEASED_AUDIO_PRESS_PLAY,
        code,
        res.status,
      );
    }
    return (await res.json()) as ProxyManifest;
  }
  const params = new URLSearchParams({ path: projectPath, mode });
  if (restore) params.set("restore", "true");
  const res = await apiSend(projectPath, {
    host: `/api/proxy/manifest?${params.toString()}`,
  });
  if (!res.ok) {
    const failure = await readApiFailure(res);
    if (!restore && failure.code === SOURCE_RELEASED_CODE) {
      throw new ApiError(RELEASED_AUDIO_PRESS_PLAY, failure.code, res.status);
    }
    throw failure;
  }
  return (await res.json()) as ProxyManifest;
}

export function audioUrl(
  projectPath: string,
  kind: "premix" | "stem" | "raw" | "processed" | "review",
  trackId?: string,
  opts?: {
    sourceId?: string;
    rerender?: boolean;
    cacheKey?: string;
  },
): string {
  if (isShareProjectKey(projectPath)) {
    const token = shareTokenFromKey(projectPath)!;
    const guestKind = kind === "raw" ? "premix" : kind;
    const params = new URLSearchParams({ kind: guestKind });
    if (trackId && (guestKind === "stem" || guestKind === "processed")) {
      params.set("track_id", trackId);
    }
    if (opts?.cacheKey) {
      params.set("v", opts.cacheKey);
    }
    return `${reviewApiBase(token)}/daw/audio?${params.toString()}`;
  }
  const params = new URLSearchParams({
    path: projectPath,
    kind,
  });
  if (trackId) {
    params.set("track_id", trackId);
  }
  if (opts?.sourceId) params.set("source_id", opts.sourceId);
  if (opts?.rerender) {
    params.set("rerender", "true");
  }
  if (opts?.cacheKey) {
    params.set("v", opts.cacheKey);
  }
  const st = getSessionToken();
  if (st) {
    params.set("token", st);
  }
  return `/api/audio?${params.toString()}`;
}

export async function ensureRecordingHere(
  projectPath: string,
  trackId: string,
  sourceId: string | null,
): Promise<void> {
  const url = audioUrl(
    projectPath,
    "raw",
    trackId,
    sourceId === null ? {} : { sourceId },
  );
  await apiFetch(projectPath, { url }, { headers: { Range: "bytes=0-0" } });
}

export async function loadSessionMeta(
  projectPath: string,
): Promise<SessionMeta> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Session sync is not available for shared guests");
  }
  const res = await apiFetch(projectPath, {
    host: `/api/session/meta?path=${encodeURIComponent(projectPath)}`,
  });
  return res.json() as Promise<SessionMeta>;
}

export async function loadSessionState(
  projectPath: string,
): Promise<SessionState | null> {
  if (isShareProjectKey(projectPath)) {
    return null;
  }
  const res = await apiSend(projectPath, {
    host: `/api/session/state?path=${encodeURIComponent(projectPath)}`,
  });
  if (res.status === 404) {
    return null;
  }
  if (!res.ok) {
    throw await readApiFailure(res);
  }
  return res.json() as Promise<SessionState>;
}

export async function postSessionState(
  projectPath: string,
  snapshot: ViewerSessionSnapshot,
): Promise<SessionState> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Session sync is not available for shared guests");
  }
  const res = await apiFetch(
    projectPath,
    { host: `/api/session/state?path=${encodeURIComponent(projectPath)}` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(snapshot),
    },
  );
  return res.json() as Promise<SessionState>;
}
