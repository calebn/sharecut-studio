/**
 * What a guest's page and the host's page say to each other on the direct
 * video channel (#6041, docs/recording-session.md "Between the pages"): the
 * text frames, how a part is sealed, and the STUN-only connection settings.
 */
import {
  DIRECT_CHANNEL_MAX_CHUNK_BYTES,
  DIRECT_CHANNEL_RECHECK_INTERVAL_BYTES,
} from "../keeper/directChannelSend";
import { VIDEO_UPLOAD_PART_BYTES } from "../keeper/videoUploadPacer";

export const DIRECT_VIDEO_LABEL = "sharecut-video-1";
export const GUARD_EVERY_BYTES = DIRECT_CHANNEL_RECHECK_INTERVAL_BYTES;
const TAG_BYTES = 16;
const IV_BYTES = 12;
const MAX_SEALED_BYTES = VIDEO_UPLOAD_PART_BYTES + TAG_BYTES;
const MAX_TICKET_CHARS = 8192;

export type PartFrame = {
  readonly t: "part";
  readonly id: number;
  readonly ticket: string;
  /** Length of the sealed part, which follows in binary frames. */
  readonly bytes: number;
  readonly epoch: number;
  readonly iv: string;
};

export type RefusedFrame = {
  readonly t: "refused";
  readonly id: number;
  readonly code: string;
  readonly retry_after_ms?: number;
};

export type VideoFrame =
  | PartFrame
  | RefusedFrame
  | { readonly t: "stored"; readonly id: number }
  /** The guest left this part for now, on purpose: their audio goes first. */
  | { readonly t: "paused"; readonly id: number }
  | { readonly t: "ping" }
  | { readonly t: "pong" };

/** The host's own refusals, beside the codes its server answers with. */
export const KEY_UNKNOWN = "video_key_unknown";
export const PART_UNREADABLE = "video_part_unreadable";
export const NOT_DIRECT = "video_not_direct";

const isCount = (value: unknown): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0;

/** One text frame, checked; null for one this page doesn't know or can't use. */
export function parseVideoFrame(text: string): VideoFrame | null {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof raw !== "object" || raw === null) return null;
  const { t, id, ticket, bytes, epoch, iv, code, retry_after_ms } =
    raw as Record<string, unknown>;
  if (t === "ping" || t === "pong") return { t };
  if (!isCount(id)) return null;
  if (t === "stored" || t === "paused") return { t, id };
  if (t === "refused") {
    if (typeof code !== "string") return null;
    return isCount(retry_after_ms)
      ? { t, id, code, retry_after_ms }
      : { t, id, code };
  }
  if (
    t !== "part" ||
    typeof ticket !== "string" ||
    ticket === "" ||
    ticket.length > MAX_TICKET_CHARS ||
    !isCount(bytes) ||
    bytes <= TAG_BYTES ||
    bytes > MAX_SEALED_BYTES ||
    !isCount(epoch) ||
    typeof iv !== "string" ||
    ivOf(iv) === null
  ) {
    return null;
  }
  return { t, id, ticket, bytes, epoch, iv };
}

export function isChunkSize(bytes: number): boolean {
  return bytes > 0 && bytes <= DIRECT_CHANNEL_MAX_CHUNK_BYTES;
}

function ivOf(text: string): Uint8Array<ArrayBuffer> | null {
  try {
    const iv = Uint8Array.from(atob(text), (char) => char.charCodeAt(0));
    return iv.byteLength === IV_BYTES ? iv : null;
  } catch {
    return null;
  }
}

function boundTo({
  id,
  ticket,
  epoch,
}: Pick<PartFrame, "id" | "ticket" | "epoch">): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(JSON.stringify([id, ticket, epoch]));
}

/** Seals one part whole; only the frame it goes with opens it. */
export async function sealPart(
  key: CryptoKey,
  part: Pick<PartFrame, "id" | "ticket" | "epoch">,
  plain: Uint8Array,
): Promise<{ frame: PartFrame; sealed: Uint8Array }> {
  const iv = crypto.getRandomValues(new Uint8Array(IV_BYTES));
  const sealed = new Uint8Array(
    await crypto.subtle.encrypt(
      { name: "AES-GCM", iv, additionalData: boundTo(part) },
      key,
      plain as Uint8Array<ArrayBuffer>,
    ),
  );
  return {
    frame: {
      t: "part",
      id: part.id,
      ticket: part.ticket,
      bytes: sealed.byteLength,
      epoch: part.epoch,
      iv: btoa(String.fromCharCode(...iv)),
    },
    sealed,
  };
}

/** The part's bytes, or null when they aren't what the frame says. */
export async function openPart(
  key: CryptoKey,
  frame: PartFrame,
  sealed: Uint8Array<ArrayBuffer>,
): Promise<Uint8Array<ArrayBuffer> | null> {
  const iv = ivOf(frame.iv);
  if (!iv) return null;
  try {
    return new Uint8Array(
      await crypto.subtle.decrypt(
        { name: "AES-GCM", iv, additionalData: boundTo(frame) },
        key,
        sealed,
      ),
    );
  } catch {
    return null;
  }
}

/** Connection settings with every TURN server and credential left out, so no relay can carry video. */
export function stunOnlyConfig(
  servers: readonly RTCIceServer[] | undefined,
): RTCConfiguration {
  const urls = (servers ?? [])
    .flatMap((server) => server.urls)
    .filter((url) => /^stuns?:/i.test(url.trim()));
  return { iceServers: urls.length > 0 ? [{ urls }] : [] };
}
