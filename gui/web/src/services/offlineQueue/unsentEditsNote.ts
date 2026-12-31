import { loadCommandQueue } from "./offlineStore";

/** A link can end with edits still waiting, as when a pause ends by turning it off: they are said, never dropped in silence. */
export async function unsentEditsNote(
  token: string,
): Promise<string | undefined> {
  const waiting = await loadCommandQueue(token).catch(() => []);
  if (waiting.length === 0) return undefined;
  return waiting.length === 1
    ? "1 edit you made here never reached the host. Tell them what you changed."
    : `${waiting.length} edits you made here never reached the host. Tell them what you changed.`;
}
