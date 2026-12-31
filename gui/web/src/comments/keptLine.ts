import type { EditHold } from "../state/editHold";
import type { HostCause } from "../state/hostReach";

const WHEN: Record<HostCause | EditHold, string> = {
  host: "when the host is back",
  device: "when you're back online",
  paused: "when the host resumes updates",
  "sign-in": "once you sign in again",
};

export function keptLine(
  noun: "Comment" | "Reply" | "Trim" | "Fade" | "Pending edit timing",
  cause: HostCause | EditHold | null,
) {
  const when = cause ? WHEN[cause] : "when you can reach the host";
  return `${noun} kept. It sends ${when}.`;
}
