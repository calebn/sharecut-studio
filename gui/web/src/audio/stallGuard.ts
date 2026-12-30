import { NETWORK_ERROR_CODE } from "../api";
import { ApiError } from "../utils/apiError";

export const STALL_MS = 15_000;
export const HOST_SLOW_CODE = "host_slow";
const STALL_MESSAGE =
  "Couldn't reach the server. Check your connection and try again.";

/**
 * A chunk request that receives nothing for `stallMs` is aborted. It fails as
 * `host_slow` if `hostAnswers` then finds the host, else as a network error.
 * Aborting `controller` fails it with the abort reason.
 */
export function stallGuard(
  request: (io: {
    signal: AbortSignal;
    progress: () => void;
  }) => Promise<ArrayBuffer>,
  controller: AbortController,
  stallMs: number = STALL_MS,
  hostAnswers: () => Promise<boolean> = async () => false,
): Promise<ArrayBuffer> {
  const { signal } = controller;
  return new Promise<ArrayBuffer>((resolve, reject) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let armed = 0;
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
    const giveUp = async (round: number) => {
      const slow = await hostAnswers();
      if (settled || round !== armed) return;
      fail(
        new ApiError(STALL_MESSAGE, slow ? HOST_SLOW_CODE : NETWORK_ERROR_CODE),
      );
      controller.abort();
    };
    const arm = () => {
      if (timer !== null) clearTimeout(timer);
      const round = ++armed;
      timer = setTimeout(() => void giveUp(round), stallMs);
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
