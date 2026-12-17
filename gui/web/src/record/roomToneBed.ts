import {
  type ByteSink,
  removeBestEffort,
  roomToneDevicePath,
  roomToneWavPath,
} from "./keeper/store";
import { sha256Hex } from "./upload/chunker";

const KEY_PATTERN = /^[0-9a-f]{32}$/;

export async function saveBedKey(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  wav: Uint8Array,
  key: string | null,
): Promise<void> {
  if (key === null) {
    return;
  }
  const path = roomToneDevicePath(sessionId, participantId);
  try {
    const sidecar = { sha256: await sha256Hex(wav), key };
    await sink.write(path, new TextEncoder().encode(JSON.stringify(sidecar)));
  } catch {
    await removeBestEffort(sink, path);
  }
}

async function bedKeyOf(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  wav: Uint8Array,
): Promise<string | null> {
  try {
    const raw = await sink.read(roomToneDevicePath(sessionId, participantId));
    if (!raw) {
      return null;
    }
    const sidecar: unknown = JSON.parse(new TextDecoder().decode(raw));
    if (typeof sidecar !== "object" || sidecar === null) {
      return null;
    }
    const { sha256, key } = sidecar as Record<string, unknown>;
    if (typeof key !== "string" || !KEY_PATTERN.test(key)) {
      return null;
    }
    return sha256 === (await sha256Hex(wav)) ? key : null;
  } catch {
    return null;
  }
}

export async function restoreBedKey(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  wav: Uint8Array,
  restore: (key: string) => void,
): Promise<void> {
  const key = await bedKeyOf(sink, sessionId, participantId, wav);
  if (key !== null) {
    restore(key);
  }
}

export async function removeBed(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
): Promise<void> {
  await removeBestEffort(sink, roomToneWavPath(sessionId, participantId));
  await removeBestEffort(sink, roomToneDevicePath(sessionId, participantId));
}
