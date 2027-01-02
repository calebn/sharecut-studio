import { PCM_WAV_HEADER_BYTES } from "../../audio/wavHeader";

function readFourcc(view: DataView, offset: number): string {
  return String.fromCharCode(
    view.getUint8(offset),
    view.getUint8(offset + 1),
    view.getUint8(offset + 2),
    view.getUint8(offset + 3),
  );
}

/**
 * Return a playable WAV Blob without copying PCM or mutating OPFS. If an
 * interrupted keeper WAV still has zeroed or mismatched RIFF/data sizes in its
 * 44-byte PCM header, prepend a patched header over `blob.slice(44, ...)`.
 */
export async function playableWavBlob(blob: Blob): Promise<Blob> {
  if (blob.size <= PCM_WAV_HEADER_BYTES) return blob;
  let headBuf: ArrayBuffer;
  try {
    headBuf = await blob.slice(0, PCM_WAV_HEADER_BYTES).arrayBuffer();
  } catch {
    return blob;
  }
  if (headBuf.byteLength < PCM_WAV_HEADER_BYTES) return blob;
  const view = new DataView(headBuf);
  if (
    readFourcc(view, 0) !== "RIFF" ||
    readFourcc(view, 8) !== "WAVE" ||
    readFourcc(view, 12) !== "fmt " ||
    readFourcc(view, 36) !== "data"
  ) {
    return blob;
  }
  const audioFormat = view.getUint16(20, true);
  if (audioFormat !== 1) return blob;
  const channels = view.getUint16(22, true);
  const sampleRate = view.getUint32(24, true);
  const bitsPerSample = view.getUint16(34, true);
  const blockAlign =
    view.getUint16(32, true) || Math.floor((channels * bitsPerSample) / 8);
  if (
    channels <= 0 ||
    sampleRate <= 0 ||
    bitsPerSample <= 0 ||
    blockAlign <= 0
  ) {
    return blob;
  }
  const rawPcm = blob.size - PCM_WAV_HEADER_BYTES;
  const alignedPcm = rawPcm - (rawPcm % blockAlign);
  if (alignedPcm <= 0) return blob;
  const riffSize = view.getUint32(4, true);
  const dataSize = view.getUint32(40, true);
  if (dataSize === alignedPcm && riffSize === 36 + alignedPcm) {
    return blob;
  }
  const patched = new Uint8Array(PCM_WAV_HEADER_BYTES);
  patched.set(new Uint8Array(headBuf, 0, PCM_WAV_HEADER_BYTES));
  const out = new DataView(patched.buffer);
  out.setUint32(4, 36 + alignedPcm, true);
  out.setUint32(28, sampleRate * blockAlign, true);
  out.setUint16(32, blockAlign, true);
  out.setUint32(40, alignedPcm, true);
  return new Blob(
    [
      patched,
      blob.slice(PCM_WAV_HEADER_BYTES, PCM_WAV_HEADER_BYTES + alignedPcm),
    ],
    { type: "audio/wav" },
  );
}
