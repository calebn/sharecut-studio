import { formatRulerTime } from "../utils/time";

/** A time as the video studio's fields show it: `0:10.0`, `30:43.2`. */
export const timeFieldText = (sec: number): string => formatRulerTime(sec, 0.1);

/** Why *field* can't be used: it holds no time. */
export const noTimeReason = (field: string): string =>
  `${field} needs a time. Type it like 1:30.5, or in seconds.`;

export const END_BEFORE_START = "The end has to be after the start.";
