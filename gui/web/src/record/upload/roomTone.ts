import { keeperPcmParts } from "./chunker";
import { uploadKeeperWav } from "./pump";
import type { RecordUploadTransport } from "./transport";

export async function uploadRoomToneWav(args: {
  wav: Uint8Array;
  transport: RecordUploadTransport;
  inputDevice?: string | null;
  signal?: AbortSignal;
}): Promise<{
  fileAck: boolean;
  landed: boolean;
  landFailed: boolean;
  landConflictReason: string | null;
}> {
  // A minute outgrows one upload part, so the bed goes up as keeper-sized parts.
  if (keeperPcmParts(args.wav).length === 0) {
    throw new Error("room tone has no audio");
  }
  const { fileAck, landed, landFailed, landConflictReason } =
    await uploadKeeperWav({
      wav: args.wav,
      takeIndex: 0,
      segmentIndex: 0,
      transport: args.transport,
      ackedParts: [],
      fileAck: false,
      kind: "room_tone",
      inputDevice: args.inputDevice ?? undefined,
      signal: args.signal,
    });
  return { fileAck, landed, landFailed, landConflictReason };
}
