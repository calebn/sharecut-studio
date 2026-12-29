import { useSyncExternalStore } from "react";
import { useDawStore } from "./dawStore";
import { loadOutbox, loadReturnedPosts } from "./outboxStore";

/** Something a guest typed and had not sent, and what to call it. */
export type UnsentText = { label: string; text: string };

const COMMENT_LABEL = "Your comment";

/** What is typed on each item of each project, in the order it was begun, until it is sent. */
let drafts: ReadonlyMap<string, UnsentText> = new Map();
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

const draftKey = (path: string, ...item: string[]) =>
  JSON.stringify([path, ...item]);

function setDraft(key: string, draft: UnsentText) {
  const next = new Map(drafts);
  if (draft.text) next.set(key, draft);
  else next.delete(key);
  drafts = next;
  for (const listener of [...listeners]) listener();
}

/**
 * What is typed on single items, such as the reply to each comment. It is still there after a look
 * at another item or stage, and goes once it is sent.
 */
export function useItemDrafts(label: string): {
  textOf: (itemId: string) => string;
  setText: (itemId: string, text: string) => void;
  /** Clears the draft that was sent as `text`, unless something else was typed meanwhile. */
  sent: (itemId: string, text: string) => void;
} {
  const path = useDawStore((s) => s.projectPath);
  const now = useSyncExternalStore(subscribe, () => drafts);
  return {
    textOf: (itemId) => now.get(draftKey(path, label, itemId))?.text ?? "",
    setText: (itemId, text) =>
      setDraft(draftKey(path, label, itemId), { label, text }),
    sent: (itemId, text) => {
      const key = draftKey(path, label, itemId);
      if (drafts.get(key)?.text.trim() === text.trim())
        setDraft(key, { label, text: "" });
    },
  };
}

/** Forgets every draft; for tests. */
export function resetItemDraftsForTests(): void {
  drafts = new Map();
}

export async function collectKeptPosts(token: string): Promise<UnsentText[]> {
  try {
    const [waiting, refused] = await Promise.all([
      loadOutbox(token),
      loadReturnedPosts(token),
    ]);
    return [...waiting, ...refused].map((row) => ({
      label: row.kind === "reply" ? "Your reply" : COMMENT_LABEL,
      text: row.body,
    }));
  } catch {
    return [];
  }
}

/**
 * Everything the guest typed and has not sent, in the order it is shown: the
 * comment composer first (its draft, or the text of a Post still in flight),
 * then the drafts on single items, then `kept`, the words this device is holding.
 * Blank entries are dropped; the text itself is handed back exactly as typed.
 * Call it before the project closes.
 */
export function collectUnsent(kept: readonly UnsentText[] = []): UnsentText[] {
  const { composer, projectPath } = useDawStore.getState();
  const found: UnsentText[] = [];
  const add = (label: string, text: string | undefined) => {
    if (text !== undefined && text.trim() !== "") found.push({ label, text });
  };
  add(COMMENT_LABEL, composer.draft?.text || composer.post?.sentText);
  const own = draftKey(projectPath).slice(0, -1);
  for (const [key, { label, text }] of drafts) {
    if (key.startsWith(`${own},`)) add(label, text);
  }
  for (const { label, text } of kept) add(label, text);
  return found;
}
