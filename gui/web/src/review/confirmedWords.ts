/**
 * Adds a confirmed word. Where its text is several words, those after it are
 * taken out, as their places hold other words now.
 */
export function confirmWord(ids: Set<string>, wordId: string, text: string) {
  ids.add(wordId);
  if (!/\s/.test(text)) return;
  const at = wordId.lastIndexOf(":") + 1;
  for (const id of ids)
    if (
      id.lastIndexOf(":") + 1 === at &&
      id.slice(0, at) === wordId.slice(0, at) &&
      Number(id.slice(at)) > Number(wordId.slice(at))
    )
      ids.delete(id);
}
