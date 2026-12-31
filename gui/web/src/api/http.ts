/**
 * The one place the frontend calls `fetch`. A project key says who is asking:
 * a host project path (session token in `X-Podcast-Token`), a `share:{token}`
 * review guest or a `record:{token}` recording guest (the token is in the URL
 * and the host token is never sent). Callers name the route for each audience
 * and never branch on the key themselves.
 */
import { noAnswerStatus } from "../guestLoadFailure";
import { authHeaders } from "../sessionAuth";
import { reviewApiBase, SHARE_PREFIX } from "../shareMode";
import { recordApiBase } from "../shareRoute";
import { noteGuestSignIn } from "../state/editHold";
import {
  hostReachEpoch,
  noteReviewAnswer,
  noteReviewTransportFailure,
  setHostReachProbe,
} from "../state/hostReach";
import { pauseAbortTimeout, withAbortTimeout } from "../utils/abortTimeout";
import {
  ApiError,
  ERROR_CODE_HEADER,
  isAbortError,
  readApiFailure,
  SOURCE_RESTORING_CODE,
} from "../utils/apiError";
import {
  endedRequestError,
  isDeadLinkAnswer,
  isLinkEnded,
  reportLinkDoubt,
} from "./linkState";

const RECORD_PREFIX = "record:";

/** The key for requests with no project: the host's own routes. */
export const HOST_KEY = "";

export const NETWORK_ERROR_CODE = "network_error";

/** A key for a recording guest, whose routes live under `/api/rec/{token}`. */
export function recordProjectKey(token: string): string {
  return `${RECORD_PREFIX}${token}`;
}

/**
 * `host` is the full path for the host. `guest` is the path under the token's
 * API base (`/api/review/{token}` or `/api/rec/{token}`). `url` is a
 * server-issued URL used as is (proxy chunk URLs already carry the token).
 */
export type ApiRoute =
  | { host: string; guest?: string }
  | { host?: undefined; guest: string }
  | { url: string };

type RouteAudience =
  | { kind: "host" }
  | { kind: "guest"; base: (token: string) => string; token: string };

function routeAudienceOf(projectKey: string): RouteAudience {
  if (projectKey.startsWith(SHARE_PREFIX)) {
    return {
      kind: "guest",
      base: reviewApiBase,
      token: projectKey.slice(SHARE_PREFIX.length),
    };
  }
  if (projectKey.startsWith(RECORD_PREFIX)) {
    return {
      kind: "guest",
      base: recordApiBase,
      token: projectKey.slice(RECORD_PREFIX.length),
    };
  }
  return { kind: "host" };
}

/** True for a host project path or the host's own key; false for a share or recording guest. */
export function isHostProjectKey(projectKey: string): boolean {
  return routeAudienceOf(projectKey).kind === "host";
}

function resolve(
  projectKey: string,
  route: ApiRoute,
  init: RequestInit | undefined,
): [string, RequestInit | undefined] {
  const audience = routeAudienceOf(projectKey);
  if ("url" in route) {
    return audience.kind === "host"
      ? [route.url, { ...init, headers: authHeaders(init?.headers) }]
      : [route.url, init];
  }
  if (audience.kind === "host") {
    if (route.host === undefined) {
      throw new Error("This route is only available to share guests");
    }
    return [route.host, { ...init, headers: authHeaders(init?.headers) }];
  }
  if (route.guest === undefined) {
    throw new ApiError("This isn't available in a shared view.", null, null);
  }
  return [`${audience.base(audience.token)}${route.guest}`, init];
}

/**
 * A call to another origin, such as the inbox broker or a bucket: no cookie,
 * referrer, cache, redirect or header of this app's. `apiSend` must not be used
 * for one, because it adds the host token.
 */
export function sendCrossOrigin(
  url: string,
  init: RequestInit,
): Promise<Response> {
  return fetch(url, {
    ...init,
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer",
    cache: "no-store",
  });
}

const RESTORE_JOB_HEADER = "X-Sharecut-Restore-Job";

export type RestoreHold = {
  wait: (jobId: string | null, retryAfterSec: number) => Promise<void>;
  end: () => void;
};

type RestoreHolder = (
  projectKey: string,
  signal: AbortSignal | null | undefined,
) => RestoreHold;

let restoreHolder: RestoreHolder | null = null;

export function setRestoreHolder(holder: RestoreHolder | null): void {
  restoreHolder = holder;
}

/** The response as the server sent it, ok or not. Transport errors are not mapped. */
export async function apiSend(
  projectKey: string,
  route: ApiRoute,
  init?: RequestInit,
): Promise<Response> {
  let hold: RestoreHold | null = null;
  try {
    for (;;) {
      const res = await sendOnce(projectKey, route, init);
      if (
        restoreHolder === null ||
        res.status !== 503 ||
        res.headers.get(ERROR_CODE_HEADER) !== SOURCE_RESTORING_CODE
      )
        return res;
      hold ??= restoreHolder(projectKey, init?.signal);
      const resume = pauseAbortTimeout(init?.signal);
      try {
        await hold.wait(
          res.headers.get(RESTORE_JOB_HEADER),
          Number(res.headers.get("Retry-After")) || 2,
        );
      } finally {
        resume();
      }
    }
  } finally {
    hold?.end();
  }
}

async function sendOnce(
  projectKey: string,
  route: ApiRoute,
  init?: RequestInit,
): Promise<Response> {
  const [url, requestInit] = resolve(projectKey, route, init);
  // Only a review share can end; host and recording keys never take part.
  const token = projectKey.startsWith(SHARE_PREFIX)
    ? projectKey.slice(SHARE_PREFIX.length)
    : null;
  if (token !== null && isLinkEnded(token)) throw endedRequestError();
  let res: Response;
  const startedAt = hostReachEpoch();
  try {
    res = await fetch(url, requestInit);
  } catch (error) {
    if (token !== null && isNoAnswer(error, requestInit?.signal)) {
      noteReviewTransportFailure(token, startedAt);
    }
    throw error;
  }
  if (token !== null) {
    const code = res.status === 503 ? res.headers.get(ERROR_CODE_HEADER) : null;
    if (noAnswerStatus(res.status, code)) {
      noteReviewTransportFailure(token, startedAt);
    } else {
      noteReviewAnswer(token, startedAt);
      if (res.ok || res.status === 401) noteGuestSignIn(token, !res.ok);
    }
  }
  // Only a 404 and a 503 have their header read: every other answer is none of this.
  if (
    token !== null &&
    res.status === 404 &&
    isDeadLinkAnswer(res.status, res.headers.get(ERROR_CODE_HEADER))
  ) {
    reportLinkDoubt(token);
  }
  return res;
}

function isTimeout(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === "TimeoutError";
}

function isNoAnswer(error: unknown, signal?: AbortSignal | null): boolean {
  return (
    isTransportFailure(error) ||
    isTimeout(error) ||
    (signal?.aborted === true && isTimeout(signal.reason))
  );
}

function isTransportFailure(error: unknown): boolean {
  return (
    error instanceof TypeError ||
    (error instanceof DOMException && error.name === "NetworkError")
  );
}

/**
 * A response that is ok. Anything else throws `ApiError` carrying the host
 * message, the `X-Sharecut-Error-Code` header and the status; an unreachable
 * server throws one with code `network_error` and no status. Aborts and
 * timeouts pass through unchanged.
 */
export async function apiFetch(
  projectKey: string,
  route: ApiRoute,
  init?: RequestInit,
): Promise<Response> {
  let res: Response;
  try {
    res = await apiSend(projectKey, route, init);
  } catch (error) {
    if (isAbortError(error) || !isTransportFailure(error)) {
      throw error;
    }
    throw new ApiError(
      "Couldn't reach the server. Check your connection and try again.",
      NETWORK_ERROR_CODE,
    );
  }
  if (!res.ok) {
    throw await readApiFailure(res);
  }
  return res;
}

const PROBE_TIMEOUT_MS = 8000;
const SLOW_PROBE_TIMEOUT_MS = 5000;

function probeShare(token: string, timeoutMs: number): Promise<Response> {
  return withAbortTimeout(timeoutMs, "The host didn't answer.", (signal) =>
    apiSend(`${SHARE_PREFIX}${token}`, { guest: "/daw/meta" }, { signal }),
  );
}

setHostReachProbe((token) => probeShare(token, PROBE_TIMEOUT_MS));

export async function hostAnswers(projectKey: string): Promise<boolean> {
  if (!projectKey.startsWith(SHARE_PREFIX)) return false;
  try {
    const res = await probeShare(
      projectKey.slice(SHARE_PREFIX.length),
      SLOW_PROBE_TIMEOUT_MS,
    );
    return !noAnswerStatus(res.status, res.headers.get(ERROR_CODE_HEADER));
  } catch {
    return false;
  }
}
