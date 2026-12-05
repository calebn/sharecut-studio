import { downloadSegmentFile } from "../api";
import { type ExportOutcome, shareOrSave } from "../utils/shareOrSave";

export type { ExportOutcome };

/** Hands the segment file to the person: the share sheet on a phone, else a download. */
export async function exportSegmentFile(
  id: string,
  signal?: AbortSignal,
): Promise<ExportOutcome> {
  const file = await (signal
    ? downloadSegmentFile(id, signal)
    : downloadSegmentFile(id));
  return shareOrSave(file, signal);
}
