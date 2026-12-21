import { ApiError } from "../utils/apiError";

export const START_WAITING_CODE = "record_start_waiting";
export const TAKE_CHANGED_REASON =
  "The take changed on another screen. Press Record again.";

export function isWaitingStart(err: unknown): boolean {
  return err instanceof ApiError && err.code === START_WAITING_CODE;
}
