import { sha256Hex } from "./upload/chunker";

const KEY_HEX_CHARS = 32;
const ALIAS_PREFIX = /^(Default|Communications) - /;

function isAlias(id: string): boolean {
  return id === "default" || id === "communications";
}

async function realDeviceId(
  id: string,
  group: string,
  label: string,
): Promise<string | null> {
  if (!isAlias(id) || group === "") {
    return null;
  }
  try {
    const all = await navigator.mediaDevices?.enumerateDevices();
    const same = (all ?? []).filter(
      (d) =>
        d.kind === "audioinput" && !isAlias(d.deviceId) && d.groupId === group,
    );
    if (same.length === 1) {
      return same[0]?.deviceId ?? null;
    }
    const bare = label.replace(ALIAS_PREFIX, "");
    const named = same.filter((d) => d.label === bare);
    return named.length === 1 ? (named[0]?.deviceId ?? null) : null;
  } catch {
    return null;
  }
}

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
  const real = await realDeviceId(id, group, track.label);
  const source =
    real !== null
      ? `id:${real}`
      : id !== "" && id !== "default"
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
