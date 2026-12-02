import { isShareProjectKey } from "./can";

/**
 * The server answers a browser that asks for a project it does not serve with
 * the app shell (HTTP 403) and the facts for the cover in a JSON element, so
 * the page is the same Status cover as every other "nothing to show here".
 * Must match `NOT_SERVED_ELEMENT_ID` in gui/server.py.
 */
export const NOT_SERVED_ELEMENT_ID = "sharecut-not-served";

/** The title of the cover for an episode this computer is not open on, wherever that cover shows. */
export const NOT_SERVED_TITLE = "This episode isn't open on this computer";

export type NotServed = {
  name: string;
  openHref: string;
  /** The host home (`/?home=1`, keeps the session token). */
  homeHref: string;
};

export function readNotServed(doc: Document = document): NotServed | null {
  const raw = doc.getElementById(NOT_SERVED_ELEMENT_ID)?.textContent;
  if (!raw) return null;
  try {
    const data: unknown = JSON.parse(raw);
    if (!data || typeof data !== "object") return null;
    const { name, open_href, home_href } = data as Record<string, unknown>;
    if (
      typeof name !== "string" ||
      typeof open_href !== "string" ||
      typeof home_href !== "string"
    ) {
      return null;
    }
    return { name, openHref: open_href, homeHref: home_href };
  } catch {
    return null;
  }
}

const PROJECT_FILE_SUFFIXES = [".sharecut", ".project.json"];
const HIDDEN_CHARACTERS = /[\p{Cc}؜‎‏‪-‮⁦-⁩]/gu;
const NAME_LIMIT = 80;

function stripHidden(text: string): string {
  return text.replace(HIDDEN_CHARACTERS, "").trim();
}

function comparable(name: string): string {
  return name.normalize("NFC").trim().replace(/\s+/g, " ").toLowerCase();
}

function shown(name: string): string {
  const letters = Array.from(name);
  return letters.length > NAME_LIMIT
    ? `${letters.slice(0, NAME_LIMIT).join("")}…`
    : name;
}

/**
 * The episode a link asked for, as a folder or file name and never a path:
 * the last `project` value, as the server acts on it. Empty when the link
 * names no usable episode.
 */
export function requestedEpisodeName(search: string): string {
  const value = new URLSearchParams(search).getAll("project").at(-1) ?? "";
  if (!value || isShareProjectKey(value)) return "";
  const parts = value.split(/[\\/]/).filter(Boolean);
  const last = parts.pop() ?? "";
  const suffix = PROJECT_FILE_SUFFIXES.find((end) => last.endsWith(end));
  const name = stripHidden(
    suffix ? (parts.pop() ?? last.slice(0, -suffix.length)) : last,
  );
  if (/[%:]/.test(name) || /^[.~]*$/.test(name)) return "";
  return name;
}

export type SentencePart = { key: string; text: string; name?: boolean };

/** The not-served sentence as parts, the names marked, so the page can isolate them and the plain text cannot differ. */
export function notServedSentenceParts(
  requested: string,
  served: string,
): SentencePart[] {
  const open = stripHidden(served);
  const link = stripHidden(requested);
  if (!link || comparable(link) === comparable(open)) {
    return [
      { key: "a", text: 'This computer is open on "' },
      { key: "b", text: shown(open), name: true },
      { key: "c", text: '".' },
    ];
  }
  return [
    { key: "d", text: 'The link is for "' },
    { key: "e", text: shown(link), name: true },
    { key: "f", text: '", but this computer is open on "' },
    { key: "g", text: shown(open), name: true },
    { key: "h", text: '".' },
  ];
}

export function notServedSentence(requested: string, served: string): string {
  return notServedSentenceParts(requested, served)
    .map((part) => part.text)
    .join("");
}
