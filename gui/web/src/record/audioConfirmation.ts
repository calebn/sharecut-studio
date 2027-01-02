export const AVAILABLE_AUDIO = "Download available audio";

export type CopyLimits = {
  available: boolean;
  waiting: boolean;
  unavailable?: boolean;
};

export function confirmationCopy(
  { available, waiting, unavailable }: CopyLimits,
  closed = false,
): string {
  const warning = unavailable
    ? "Some audio on this device couldn't be verified. Keep this browser's data and try again."
    : "";
  if (!waiting) return warning;
  const held = available
    ? "More audio is saved on this device, waiting for room confirmation."
    : "No audio is available to download yet. Your audio is saved on this device, waiting for room confirmation.";
  const retry = closed
    ? "Keep this browser's data."
    : "Reopen the link in this browser when the host is online.";
  return [
    `${held} ${retry} Without confirmation, that audio can't be played.`,
    warning,
  ]
    .filter(Boolean)
    .join(" ");
}
