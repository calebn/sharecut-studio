import { readFileSync } from "node:fs";
import { join } from "node:path";

/** The system and expanded Player styles, in their import order. */
export const systemCss = (): string =>
  ["system.css", "system-player-ab.css", "system-player-expanded.css"]
    .map((file) =>
      readFileSync(
        join(import.meta.dirname, "../styles/partials", file),
        "utf8",
      ),
    )
    .join("\n");
