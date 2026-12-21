import { readLocal, writeLocal } from "../utils/storage";

const PREFIX = "sharecut:video-program-dismissed:";

const keyOf = (path: string): string => `${PREFIX}${encodeURIComponent(path)}`;

export const isCardDismissed = (path: string): boolean =>
  readLocal(keyOf(path)) === "1";

export const dismissCard = (path: string): void => {
  writeLocal(keyOf(path), "1");
};
