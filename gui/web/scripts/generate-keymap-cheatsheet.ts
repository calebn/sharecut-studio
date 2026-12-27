#!/usr/bin/env node
/**
 * Generate ShareCut Studio shortcut cheatsheets from KEYMAP_COMMANDS + COMMANDS.
 *
 * Writes:
 *   docs/daw-shortcuts.md          — engineer README
 *   ux/pages/shortcuts.md          — UX site (Copy Markdown → Google Docs)
 *
 * Usage (from repo root):
 *   make cheatsheet
 *   make cheatsheet-check
 *
 * Implementation: ``cd gui/web && npx vite-node scripts/generate-keymap-cheatsheet.ts``
 */

import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { COMMANDS, listCatalogIds } from "../src/commands/catalog";
import {
  KEYMAP_CATEGORY_ORDER,
  KEYMAP_COMMANDS,
  type KeymapCommand,
} from "../src/keymap/registry";

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = join(__dirname, "../../..");

const WHEN_HINTS: Record<string, string> = {
  always: "Always (when not typing in a field or on a focused Scrub field)",
  layoutShell:
    "Desktop or tablet shell (when not typing in a field or on a focused Scrub field)",
  editorFocused: "Timeline or Script focused",
  transportKeys:
    "Timeline or Script focused, the Video studio open, or reviewing switches",
  timelineFocused: "Timeline focused",
  timelineItemFocused: "A clip, suggestion or one of its handles focused",
  canSuggestStructural: "Structural edits allowed",
  hasProject: "Project loaded",
  recordRoomOpen: "Host, with a record room open",
  canArmRange: "Project loaded; a link needs Editor access",
  timelineSurface: "Project loaded, on a link with a timeline",
  editStageOrRangeSuggest: "Edit stage, or a link that suggests edits",
  editStageSaveSegment: "Host in Edit with a saveable selection",
  editStageInsertSegment: "Host in Edit with a project loaded",
  "stageAllowed:record": "Project loaded, host only",
  "stageAllowed:prepare": "Project loaded, host only",
  "stageAllowed:edit": "Project loaded, host or editor link",
  "stageAllowed:review": "Project loaded",
  "stageAllowed:deliver": "Project loaded, host or editor link",
  canUndo: "Something to undo (host or Editor)",
  canRedo: "Something to redo (host or Editor)",
  canApplyPass12: "Host or shared edit mode",
  canRefreshMix: "Refresh mix allowed",
  canIngestMedia: "Media ingest allowed",
  canEditMix: "Host or shared edit mode",
  canEditEnvelopes: "Host or shared edit mode",
  canComment: "Host or a link that can comment",
  canManageProjects: "Host project management",
  canFixText: "Host or an editor link, words loaded",
  hostProjectLoaded: "Loaded host project",
  following: "While following another client",
  playbackSpeedAvailable:
    "Host, or a review link that plays a published version (when not typing in a field or on a focused Scrub field)",
  toastShown: "A message is showing",
  historyPreviewing: "Viewing an earlier point from History (host)",
  stageHandoffReady: "Prepare stage with an available hand-off (host)",
  programShown: "A project with cameras and a Program",
  programKeysActive:
    "A project with cameras, in Edit or with the Video studio open (desktop or tablet)",
  programPreviewActive:
    "A project with cameras and its picture on screen, in Edit or in the Video studio",
  pictureInEdit:
    "A project with cameras, in Edit with the Script beside the timeline",
  programLivePin: "A live camera switch is running",
  shotSelected: "A shot selected in a project with cameras",
  programReviewing:
    "While reviewing the director's switches, in Edit or with the Video studio open (desktop or tablet)",
  programHasUnreviewed: "The director made switches you have not reviewed",
  programCanDirect: "Two synced cameras and the director off",
};

const MARKER_START = "<!-- keymap-cheatsheet:generated -->";
const MARKER_END = "<!-- /keymap-cheatsheet:generated -->";

function defaultShortcut(cmd: KeymapCommand): string {
  // Ignore localStorage remaps for published docs.
  const primary = cmd.keys[0];
  if (!primary) {
    return "";
  }
  if (cmd.displayKeys) {
    return cmd.requireAlt ? `Alt+${cmd.displayKeys}` : cmd.displayKeys;
  }
  if (primary === " " || primary === "Space") {
    return cmd.requireShift ? "Shift+Space" : "Space";
  }
  const parts: string[] = [];
  if (cmd.requireMod) {
    parts.push("Mod");
  }
  if (cmd.requireAlt) {
    parts.push("Alt");
  }
  if (cmd.requireShift || cmd.shiftKeys?.includes(primary)) {
    parts.push("Shift");
  }
  parts.push(primary === "?" ? "?" : primary);
  return parts.join("+");
}

function byCategory(cmds: readonly KeymapCommand[]) {
  const out: Record<string, KeymapCommand[]> = {};
  for (const cat of KEYMAP_CATEGORY_ORDER) {
    out[cat] = [];
  }
  for (const cmd of cmds) {
    (out[cmd.category] ??= []).push(cmd);
  }
  return out;
}

function generatedBody(linkStyle: "docs" | "ux"): string {
  const keymapHref =
    linkStyle === "docs"
      ? "[`gui/web/src/keymap/registry.ts`](../gui/web/src/keymap/registry.ts)"
      : "[`gui/web/src/keymap/registry.ts`](https://github.com/calebn/sharecut-studio/blob/main/gui/web/src/keymap/registry.ts)";
  const catalogHref =
    linkStyle === "docs"
      ? "[`gui/web/src/commands/catalog.ts`](../gui/web/src/commands/catalog.ts)"
      : "[`gui/web/src/commands/catalog.ts`](https://github.com/calebn/sharecut-studio/blob/main/gui/web/src/commands/catalog.ts)";

  const lines: string[] = [];
  lines.push("");
  lines.push(
    `> **Auto-generated** from ${keymapHref} and ${catalogHref}. Do not edit by hand — run \`make cheatsheet\`.`,
  );
  lines.push("");
  lines.push(
    "Shortcuts dispatch through the ShareCut Studio command bus (`execute(id)`). Character keys (letters, digits, Space) are scoped by context (WCAG 2.1.4). **Mod** = ⌘ on macOS / Ctrl elsewhere. A **Scrub field** is a draggable number in the Inspector or a track header; while it has focus it keeps every key except Escape, so these shortcuts (Mod+Z, S, Backspace and the rest) do not run from it. A focused radio (a Person choice) keeps the bare arrow keys, and a segment of a segmented control (the track Kind) keeps Arrow Up and Down, so those keys do not move the track from there. A focused toast message that scrolls, and a phone's focused **Camera video** sheet, keep Arrow Up and Down, Page Up and Down, Home, End and Space to scroll.",
  );
  lines.push("");
  lines.push(
    "Open the in-app cheatsheet with **/** or **?** while ShareCut Studio is focused.",
  );
  lines.push("");

  lines.push(
    "A stage shortcut announces the new stage and moves focus into its content, including when Stage bar padding had focused the current tab. Direct tab activation leaves the announcement to the tab. The compact Stage menu uses the same announcement path as a shortcut.",
  );
  lines.push("");

  const grouped = byCategory(KEYMAP_COMMANDS);
  for (const cat of KEYMAP_CATEGORY_ORDER) {
    const rows = grouped[cat] ?? [];
    if (!rows.length) {
      continue;
    }
    lines.push(`## ${cat}`);
    lines.push("");
    lines.push("| Shortcut | Command | When | Notes |");
    lines.push("|----------|---------|------|-------|");
    for (const cmd of rows) {
      const shortcut = defaultShortcut(cmd);
      const when = WHEN_HINTS[cmd.when] ?? cmd.when;
      const noteParts = [cmd.notes, cmd.collision].filter(Boolean);
      const notes = noteParts.join(" — ").replace(/\|/g, "\\|");
      const shortcutCell = shortcut ? `\`${shortcut}\`` : "No key";
      lines.push(
        `| ${shortcutCell} | ${cmd.label} (\`${cmd.id}\`) | ${when} | ${notes} |`,
      );
    }
    lines.push("");
  }

  const bound = new Set(KEYMAP_COMMANDS.map((c) => c.id));
  const unbound = listCatalogIds().filter((id) => !bound.has(id));
  if (unbound.length) {
    lines.push("## Commands without default keys");
    lines.push("");
    lines.push(
      "Available via toolbar / `execute`; some also appear in Commands and shortcuts (`/` or `?`). Commands that need caller-provided arguments, such as `comment.resolve`, or a timeline/transcript target are omitted from its runnable Actions. Argument-taking commands can run through `execute` with their input; contextual actions run from their owning controls, which may use gesture or API paths. The catalog's `palette` flag changes visibility, not permissions. Agents use session/document APIs — not these ids.",
    );
    lines.push("");
    lines.push("| Command | Id | When | Notes |");
    lines.push("|---------|----|------|-------|");
    for (const id of unbound) {
      const def = COMMANDS[id];
      if (!def) {
        continue;
      }
      const when = WHEN_HINTS[def.when] ?? def.when;
      const notes = (def.notes ?? "").replace(/\|/g, "\\|");
      lines.push(`| ${def.label} | \`${id}\` | ${when} | ${notes} |`);
    }
    lines.push("");
  }

  lines.push("## Governance");
  lines.push("");
  lines.push(
    "- New shortcuts: add a `KEY_BINDINGS` row in `gui/web/src/keymap/registry.ts` (label, category and `when` come from `COMMANDS` in `gui/web/src/commands/catalog.ts`) + `commands/` handler; call `execute` from buttons.",
  );
  lines.push(
    "- Never add a second window `keydown` listener — see `gui/web/src/commands/governance.test.ts`.",
  );
  lines.push(
    "- Regenerate this page: `make cheatsheet`. CI/pre-commit: `make cheatsheet-check`.",
  );
  lines.push("");

  return lines.join("\n");
}

function wrapEngineerDoc(body: string): string {
  return [
    "# ShareCut Studio keyboard shortcuts",
    "",
    "Engineer reference for ShareCut Studio shortcuts and the command bus.",
    "",
    "Partner-facing copy (UX site / Google Docs): [ux/pages/shortcuts.md](../ux/pages/shortcuts.md) — live at [ux.sharecut.studio/#/shortcuts](https://ux.sharecut.studio/#/shortcuts) (**Copy Markdown** → paste into Google Docs).",
    "",
    "Full host surface matrix (command / MCP / CLI / skill): [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities).",
    "",
    MARKER_START,
    body.trimEnd(),
    MARKER_END,
    "",
  ].join("\n");
}

function wrapUxPage(body: string): string {
  return [
    "# Keyboard shortcuts",
    "",
    "ShareCut Studio shortcut reference for hosts and UX partners.",
    "",
    "> **Google Docs:** use **Copy Markdown** on this UX site, then paste into Docs. Keep this page as the source of truth — it regenerates from the product keymap.",
    "",
    "Live product cheatsheet: press **/** or **?** in ShareCut Studio.",
    "",
    "Host capability matrix (GUI / MCP / CLI / skills): [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities).",
    "",
    MARKER_START,
    body.trimEnd(),
    MARKER_END,
    "",
    "## Related",
    "",
    "- [Screen inventory](#/screens)",
    "- Capabilities catalog: [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities)",
    "- Engineer doc: [docs/daw-shortcuts.md](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-shortcuts.md)",
    "- Command bus: [docs/daw-editing.md](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md)",
    "",
  ].join("\n");
}

function extractGenerated(full: string): string | null {
  const start = full.indexOf(MARKER_START);
  const end = full.indexOf(MARKER_END);
  if (start < 0 || end < 0 || end < start) {
    return null;
  }
  return full.slice(start + MARKER_START.length, end).trim();
}

function writeOrCheck(path: string, content: string, check: boolean): boolean {
  let existing = "";
  try {
    existing = readFileSync(path, "utf8");
  } catch {
    existing = "";
  }
  if (check) {
    if (existing !== content) {
      console.error(`cheatsheet out of date: ${path}`);
      console.error("Run: make cheatsheet");
      return false;
    }
    return true;
  }
  writeFileSync(path, content, "utf8");
  console.log(`wrote ${path}`);
  return true;
}

const check = process.argv.includes("--check");

const docsPath = join(REPO_ROOT, "docs/daw-shortcuts.md");
const uxPath = join(REPO_ROOT, "ux/pages/shortcuts.md");

const okDocs = writeOrCheck(
  docsPath,
  wrapEngineerDoc(generatedBody("docs")),
  check,
);
const okUx = writeOrCheck(uxPath, wrapUxPage(generatedBody("ux")), check);

// Sanity: generated markers present and keymap non-empty
if (KEYMAP_COMMANDS.length < 1) {
  console.error("KEYMAP_COMMANDS is empty");
  process.exit(1);
}
if (check && okDocs && okUx) {
  const gen = extractGenerated(readFileSync(docsPath, "utf8"));
  if (!gen?.includes("transport.togglePlay")) {
    console.error("generated section missing expected command id");
    process.exit(1);
  }
  const bound = new Set(KEYMAP_COMMANDS.map((c) => c.id));
  const dangling = gen
    .split("\n")
    .filter((line) => /`[^`]*[^`+]\+`/.test(line));
  if (dangling.length) {
    console.error(
      `dangling modifier in shortcut cell:\n${dangling.join("\n")}`,
    );
    process.exit(1);
  }
  for (const c of KEYMAP_COMMANDS) {
    if (!gen.includes(c.id)) {
      console.error(`docs generated body missing keymap id ${c.id}`);
      process.exit(1);
    }
  }
  for (const id of listCatalogIds()) {
    if (bound.has(id)) continue;
    if (!gen.includes(id)) {
      console.error(`docs generated body missing unbound id ${id}`);
      process.exit(1);
    }
  }
  console.log("cheatsheet up to date");
}

process.exit(okDocs && okUx ? 0 : 1);
