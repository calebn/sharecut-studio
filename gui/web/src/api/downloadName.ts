const PLAIN_NAME = /filename="([^"]+)"/;
const NAME_IN_ANY_LANGUAGE = /filename\*=utf-8''([^;\s]+)/i;
/** Letters, digits and their vowel signs in any language, with `.`, `_` and `-`. */
const SAFE_NAME = /^[\p{L}\p{N}\p{Mn}\p{Mc}._-]+$/u;

function decoded(name: string): string {
  try {
    return decodeURIComponent(name);
  } catch {
    return "";
  }
}

/** The file name the server gives a download, or *usual* when it gives none that is safe. */
export function downloadName(res: Response, usual: string): string {
  const header = res.headers.get("content-disposition") ?? "";
  const named =
    decoded(NAME_IN_ANY_LANGUAGE.exec(header)?.[1] ?? "") ||
    (PLAIN_NAME.exec(header)?.[1] ?? "");
  return SAFE_NAME.test(named) ? named : usual;
}
