import { seatTranscript } from "../src/document/seatWords";
import type { CombinedUtterance } from "../src/types/project";

/** A response's transcript rows with each word on its row, as the app holds them. */
export function seatedRows(transcript: unknown): CombinedUtterance[] {
  const seated = seatTranscript(transcript).transcript as
    | { utterances: CombinedUtterance[] }
    | undefined;
  return seated?.utterances ?? [];
}
