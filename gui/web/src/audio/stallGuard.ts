import { NETWORK_ERROR_CODE } from "../api";
import { ApiError } from "../utils/apiError";

export const STALL_MS = 15_000;
const STALL_MESSAGE =
  "Couldn't reach the server. Check your connection and try again.";

/**
 * A chunk request that receives nothing for `stallMs` is aborted and fails as a
 * network error. Aborting `controller` fails it with the abort reason.
 */
export function stallGuard(
  request: (io: {
    signal: AbortSignal;
    progress: () => void;
  }) => Promise<ArrayBuffer>,
  controller: AbortController,
  stallMs: number = STALL_MS,
): Promise<ArrayBuffer> {
  const { signal } = controller;
  return new Promise<ArrayBuffer>((resolve, reject) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const settle = () => {
      settled = true;
      if (timer !== null) clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
    };
    const fail = (error: unknown) => {
      if (settled) return;
      settle();
      reject(error);
    };
    const cancel = () => fail(signal.reason);
    signal.addEventListener("abort", cancel);
    const arm = () => {
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(() => {
        fail(new ApiError(STALL_MESSAGE, NETWORK_ERROR_CODE));
        controller.abort();
      }, stallMs);
    };
    arm();
    try {
      request({
        signal,
        progress: () => {
          if (!settled) arm();
        },
      }).then((bytes) => {
        if (settled) return;
        settle();
        resolve(bytes);
      }, fail);
    } catch (error) {
      fail(error);
    }
  });
}
