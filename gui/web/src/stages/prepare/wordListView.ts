import type { WordRow } from "./useWordList";

export type WordSort = "newest" | "az";

export type KeyedWord = { row: WordRow; key: string };

const collator = new Intl.Collator(undefined, {
  sensitivity: "base",
  numeric: true,
});

const LETTER_FOLDS: Record<string, string> = {
  ł: "l",
  ø: "o",
  đ: "d",
  ð: "d",
  þ: "th",
  ß: "ss",
  æ: "ae",
  œ: "oe",
};
const LETTER_FOLD = new RegExp(`[${Object.keys(LETTER_FOLDS).join("")}]`, "g");

export function foldText(text: string): string {
  return text
    .toLowerCase()
    .replace(LETTER_FOLD, (one) => LETTER_FOLDS[one] ?? one)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .normalize("NFC")
    .replace(/\s+/g, " ")
    .trim();
}

export function keyWordRows(rows: readonly WordRow[]): KeyedWord[] {
  return rows.map((row) => ({
    row,
    key: `${foldText(row.match)}\u0001${foldText(row.replace)}`,
  }));
}

export function filterWordRows(
  keyed: readonly KeyedWord[],
  query: string,
): readonly KeyedWord[] {
  const folded = foldText(query);
  if (folded === "") return keyed;
  const tokens = folded.split(" ");
  return keyed.filter(({ key }) =>
    tokens.every((token) => key.includes(token)),
  );
}

export function orderWordRows(
  rows: readonly WordRow[],
  sort: WordSort,
): readonly WordRow[] {
  if (sort === "newest") return rows;
  return rows
    .map((row, at) => ({ row, at }))
    .sort(
      (a, b) =>
        collator.compare(a.row.replace, b.row.replace) ||
        collator.compare(a.row.match, b.row.match) ||
        a.at - b.at,
    )
    .map(({ row }) => row);
}
