import { readFileSync } from "node:fs";
import { join } from "node:path";

/** The system and expanded Player styles, in their import order. */
export const systemCss = (): string =>
  [
    "system.css",
    "system-header.css",
    "system-player.css",
    "system-player-fit.css",
    "system-listen.css",
    "system-cover.css",
    "system-cards.css",
    "system-home.css",
    "system-people.css",
    "system-prepare.css",
    "system-action-bar.css",
    "system-markers.css",
    "system-script.css",
    "system-script-tools.css",
    "system-timeline-clips.css",
    "system-timeline-grid.css",
    "system-inspector.css",
    "system-player-ab.css",
    "system-player-expanded.css",
  ]
    .map((file) =>
      readFileSync(
        join(import.meta.dirname, "../styles/partials", file),
        "utf8",
      ),
    )
    .join("\n");
