import { sha256Hex } from "./upload/chunker";

const KEY_HEX_CHARS = 32;

export async function inputDeviceKey(
  stream: MediaStream | null | undefined,
  salt: string,
): Promise<string | null> {
  let track: MediaStreamTrack | undefined;
  let settings: MediaTrackSettings;
  try {
    track = stream?.getAudioTracks()[0];
    settings = track?.getSettings() ?? {};
  } catch {
    return null;
  }
  if (!track) {
    return null;
  }
  const id = settings.deviceId ?? "";
  const group = settings.groupId ?? "";
  const source =
    id !== "" && id !== "default"
      ? `id:${id}`
      : group !== ""
        ? `group:${group}|${track.label}`
        : "";
  if (source === "") {
    return null;
  }
  const hex = await sha256Hex(new TextEncoder().encode(`${salt}|${source}`));
  return hex.slice(0, KEY_HEX_CHARS);
}
