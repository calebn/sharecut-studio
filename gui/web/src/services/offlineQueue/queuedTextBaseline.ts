import { DocumentCommand } from "../../types/documentCommands.generated";
import type { QueuedCommand } from "./offlineStore";

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const same = (a: unknown, b: unknown) =>
  JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

const FEED_EDITS: ReadonlySet<string> = new Set([
  DocumentCommand.SetFeedField,
  DocumentCommand.ClearFeedField,
]);

/** One queued edit of a text: what it was based on, and what it leaves. */
type TextEdit = { seen: unknown; left: unknown };

/**
 * Whether *seen* is a text that this page's own waiting edits replace: the one before them, or
 * one of theirs. Only the last edits that build on each other count.
 */
function isOwnText(edits: readonly TextEdit[], seen: unknown): boolean {
  for (let i = edits.length - 1; i >= 0; i -= 1) {
    const edit = edits[i];
    if (!edit) return false;
    if (same(edit.seen, seen) || same(edit.left, seen)) return true;
    if (!same(edits[i - 1]?.left, edit.seen)) return false;
  }
  return false;
}

function feedBaseline(
  queue: readonly QueuedCommand[],
  { payload }: QueuedCommand,
): Record<string, unknown> | undefined {
  const { expected } = payload;
  if (!isRecord(expected)) return undefined;
  const edits = queue
    .filter(
      (item) => FEED_EDITS.has(item.type) && item.payload.key === payload.key,
    )
    .map(({ payload: { expected: based, value } }) => ({
      seen: isRecord(based) ? based.value : undefined,
      left: value,
    }));
  const left = edits.at(-1)?.left ?? null;
  if (same(left, expected.value) || !isOwnText(edits, expected.value))
    return undefined;
  return { value: left };
}

function namesBaseline(
  queue: readonly QueuedCommand[],
  { payload }: QueuedCommand,
): Record<string, unknown> | undefined {
  const { expected } = payload;
  if (!isRecord(expected)) return undefined;
  const renames = queue.filter(
    (item) =>
      item.type === DocumentCommand.SetTrackMeta &&
      item.payload.track_id === payload.track_id,
  );
  const next = { ...expected };
  for (const name of ["label", "speaker"]) {
    const edits = renames
      .filter((item) => item.payload[name] != null)
      .map(({ payload: { expected: based, [name]: left } }) => ({
        seen: isRecord(based) ? based[name] : undefined,
        left,
      }));
    if (expected[name] !== undefined && isOwnText(edits, expected[name]))
      next[name] = edits.at(-1)?.left;
  }
  // A new speaker can rename a split track too, and only the host knows whether it does.
  const lastRename = (name: string) =>
    renames.findLastIndex((item) => item.payload[name] != null);
  if (lastRename("speaker") > lastRename("label")) delete next.label;
  return next;
}

/**
 * Base a queued listing value or track name on the previous queued edit of the same one.
 *
 * Replay applies queued commands in order, so by the time this one runs the host holds the
 * predecessor's text. A page that was reloaded meanwhile still shows the text from before it.
 * An edit based on anything else, such as someone's newer text, keeps what it saw.
 */
export function chainQueuedTextBaseline(
  queue: readonly QueuedCommand[],
  cmd: QueuedCommand,
): QueuedCommand {
  const expected = FEED_EDITS.has(cmd.type)
    ? feedBaseline(queue, cmd)
    : cmd.type === DocumentCommand.SetTrackMeta
      ? namesBaseline(queue, cmd)
      : undefined;
  return expected ? { ...cmd, payload: { ...cmd.payload, expected } } : cmd;
}
