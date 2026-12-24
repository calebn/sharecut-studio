/**
 * Builds the command palette's rows from the command catalog (the single
 * source), with each command's shortcut (in the Menu's platform form, ⌘E
 * or Ctrl+E) and remap from the live keymap registry. It imports the store-bound registry at runtime, so
 * CommandPaletteView.tsx and its stories import the store-free model from
 * `paletteSearch.ts` instead.
 */

import type { RecentProject } from "../../api";
import { COMMANDS, listCatalogIds } from "../../commands/catalog";
import { COMMAND_DESCRIPTIONS } from "../../commands/commandDescriptions";
import {
  type CommandContext,
  evaluateWhen,
  gateNeverRuns,
} from "../../commands/context";
import { historyPreviewBlocks } from "../../commands/execute";
import {
  armRangeReason,
  RANGE_ACTIONS,
  type RangeAction,
  rangeActionReason,
} from "../../commands/rangeActions";
import type { CommandDef } from "../../commands/types";
import {
  KEYMAP_CATEGORY_ORDER,
  keymapCommandById,
  shortcutChoicesFor,
} from "../../keymap/registry";
import { formatChordsInText } from "../../keymap/shortcutDisplay";
import { HISTORY_PREVIEW_REASON } from "../../state/historyPreviewSlice";
import type { SystemIconName } from "../../system/icons";
import { STAGES, VERBS, type VerbDef } from "../../system/verbs";
import type { ChapterMarker, SavedSnapshotView } from "../../types/project";
import { chapterTitle } from "../../utils/chapterTitle";
import { unavailableReason } from "../../utils/disabledReason";
import { isApplePlatform } from "../../utils/platform";
import { formatTimeShort } from "../../utils/time";
import type {
  PaletteCommand,
  PaletteCommandGroup,
  PaletteEntry,
} from "./paletteSearch";

/** Verb icon by command id: the first verb in the table that names the command. */
const VERB_ICONS = new Map<string, SystemIconName>();
for (const verb of VERBS as readonly VerbDef[]) {
  if (
    verb.commandId != null &&
    verb.icon !== null &&
    !VERB_ICONS.has(verb.commandId)
  ) {
    VERB_ICONS.set(verb.commandId, verb.icon);
  }
}
const STAGE_ICONS = new Map(STAGES.map((s) => [`stage.${s.id}`, s.icon]));

const STAGE_ROW_IDS = new Set([
  "stage.record",
  "stage.prepare",
  "stage.edit",
  "stage.review",
  "stage.deliver",
  "stage.handoff",
]);

function groupOf(id: string): PaletteCommandGroup | undefined {
  return STAGE_ROW_IDS.has(id)
    ? "stages"
    : id.startsWith("help.")
      ? "help"
      : undefined;
}

const RANGE_ACTION_BY_COMMAND = new Map<string, RangeAction>(
  RANGE_ACTIONS.map((action) => [`range.${action}`, action]),
);

/** A range row shows the reason its press would give, so it says "Choose a range" before the click does. */
function rangeRowReason(id: string): string | null {
  const action = RANGE_ACTION_BY_COMMAND.get(id);
  if (action) return rangeActionReason(action);
  return id === "range.arm" ? armRangeReason() : null;
}

function rowDisabledReason(
  def: CommandDef,
  pointerCtx: CommandContext,
): string | null {
  if (historyPreviewBlocks(def)) return HISTORY_PREVIEW_REASON;
  const gate = evaluateWhen(def.when, pointerCtx);
  if (!gate.ok) return gate.reason;
  if (def.id === "stage.handoff") {
    return unavailableReason(pointerCtx.stageHandoff?.disabledReason) ?? null;
  }
  return rangeRowReason(def.id);
}

/**
 * Runnable catalog commands in category order. A palette click runs a command
 * the way a pointer does, so focus-only keyboard gates (timeline or transcript
 * focus) count as met; every other `when` gate gives the row its reason. On
 * Home (`scope: "home"`) only the commands marked `home` in the catalog count.
 */
export function paletteCommands(
  ctx: CommandContext,
  scope?: "home",
): PaletteCommand[] {
  const pointerCtx: CommandContext = {
    ...ctx,
    timelineFocused: true,
    editorFocused: true,
  };
  const rows = listCatalogIds()
    .map((id) => COMMANDS[id])
    // The palette does not list itself.
    .filter(
      (def): def is NonNullable<typeof def> =>
        def != null &&
        def.paletteRunnable !== false &&
        def.id !== "ui.toggleCommandPalette" &&
        (scope !== "home" || def.home === true) &&
        !gateNeverRuns(def.when, ctx),
    )
    .map((def): PaletteCommand => {
      const keyed = keymapCommandById(def.id);
      const group = groupOf(def.id);
      const icon = STAGE_ICONS.get(def.id) ?? VERB_ICONS.get(def.id);
      return {
        id: def.id,
        label: def.label,
        category: def.category,
        ...(def.keywords ? { keywords: def.keywords } : {}),
        shortcut: shortcutChoicesFor(def.id).join(" or ") || null,
        ...(keyed ? { defaultKey: keyed.keys[0] } : {}),
        ...(keyed?.remappable === false ? { fixedKeys: true as const } : {}),
        ...(keyed?.collision
          ? {
              note: formatChordsInText(keyed.collision, isApplePlatform()),
            }
          : {}),
        ...(COMMAND_DESCRIPTIONS[def.id]
          ? { description: COMMAND_DESCRIPTIONS[def.id] }
          : {}),
        disabledReason: rowDisabledReason(def, pointerCtx),
        ...(group ? { group } : {}),
        ...(icon ? { icon } : {}),
      };
    });
  const sorted = KEYMAP_CATEGORY_ORDER.flatMap((category) =>
    rows.filter((row) => row.category === category),
  );
  if (scope !== "home" && ctx.toastUndoMessage) {
    sorted.unshift({
      id: "feedback.undoToast",
      label: `Undo: ${ctx.toastUndoMessage}`,
      category: "history",
      shortcut: null,
      description: COMMAND_DESCRIPTIONS["feedback.undoToast"],
      disabledReason:
        ctx.historyPreviewing && ctx.toastUndoHistory
          ? HISTORY_PREVIEW_REASON
          : null,
    });
  }
  return sorted;
}

export type PalettePerson = {
  clientId: string;
  name: string;
  srName: string;
  roleLabel: string | null;
  following: boolean;
  goTo?: boolean;
};

function srLabelOf(person: PalettePerson): { srLabel?: string } {
  return person.srName === person.name ? {} : { srLabel: person.srName };
}

function personContext(person: PalettePerson): string {
  return [person.roleLabel, person.following ? "following" : null]
    .filter((part) => part !== null)
    .join(", ");
}

export type PaletteEntrySources = {
  chapters: readonly ChapterMarker[];
  snapshots?: readonly SavedSnapshotView[];
  /** The host's recent projects (`/api/projects/recent`); empty for guests. */
  projects: readonly RecentProject[];
  /** Live remote clients in the session. */
  people: readonly PalettePerson[];
  /** The open project, left out of Projects. */
  projectPath: string;
};

/**
 * Projects, People and Chapters rows. Each runs a registry command, and one
 * whose command is gated off for this role (Open project for a guest link) is
 * left out rather than shown disabled.
 */
export function paletteEntries(
  ctx: CommandContext,
  src: PaletteEntrySources,
): PaletteEntry[] {
  const allowed = (commandId: string) => {
    const def = COMMANDS[commandId];
    return def != null && evaluateWhen(def.when, ctx).ok;
  };
  const out: PaletteEntry[] = [];
  if (allowed("project.open")) {
    for (const p of src.projects) {
      if (p.folder_missing || p.path === src.projectPath) {
        continue;
      }
      out.push({
        id: `project:${p.path}`,
        group: "projects",
        label: p.name,
        context: p.chip.text,
        verb: "Open",
        commandId: "project.open",
        args: { path: p.path },
      });
    }
  }
  if (allowed("presence.follow")) {
    for (const person of src.people) {
      out.push({
        id: `person:${person.clientId}`,
        group: "people",
        label: person.name,
        ...srLabelOf(person),
        context: personContext(person),
        verb: person.following ? "Stop following" : "Follow",
        commandId: "presence.follow",
        args: { clientId: person.clientId },
      });
    }
  }
  if (allowed("presence.goTo")) {
    for (const person of src.people) {
      if (!person.goTo) continue;
      out.push({
        id: `person:goTo:${person.clientId}`,
        group: "people",
        label: person.name,
        ...srLabelOf(person),
        context: person.roleLabel ?? "",
        verb: "Go to",
        commandId: "presence.goTo",
        args: { clientId: person.clientId },
      });
    }
  }
  if (allowed("transport.seek")) {
    const seen = new Map<string, number>();
    [...src.chapters]
      .sort((a, b) => a.time - b.time)
      .forEach((c) => {
        // The nth chapter with the same time and title gets `#n`, so ids stay unique and stable.
        const base = `chapter:${c.time}:${c.title}`;
        const n = seen.get(base) ?? 0;
        seen.set(base, n + 1);
        out.push({
          id: n === 0 ? base : `${base}#${n}`,
          group: "chapters",
          label: chapterTitle(c.title) || "Untitled chapter",
          context: formatTimeShort(c.time),
          verb: "Go to",
          commandId: "transport.seek",
          args: { sec: c.time },
        });
      });
  }
  if (allowed("history.preview")) {
    for (const snapshot of src.snapshots ?? []) {
      out.push({
        id: `snapshot:${snapshot.id}`,
        group: "snapshots",
        label: snapshot.name,
        verb: "Go back to snapshot",
        commandId: "history.preview",
        args: { snapshotId: snapshot.id },
      });
    }
  }
  return out;
}
