import {
  useEffect,
  useMemo,
  useReducer,
  useState,
  useSyncExternalStore,
} from "react";
import { flushSync } from "react-dom";
import { listRecentProjects, type RecentProject } from "../../api";
import { COMMANDS } from "../../commands/catalog";
import { buildCommandContext } from "../../commands/context";
import { execute } from "../../commands/execute";
import { gestureNeeds } from "../../commands/gestures";
import { executePointerCommand } from "../../commands/pointer";
import { announceFailure, runAndAnnounceRefusal } from "../../commands/refusal";
import {
  stageHandoffAction,
  subscribeStageHandoff,
} from "../../commands/stageHandoff";
import { useShortTouchScreen } from "../../hooks/useShortTouchScreen";
import { useTouchCapable } from "../../hooks/useTouchCapable";
import {
  keymapCommandById,
  keysWithDoubtfulRemap,
  remapConflict,
  remapMayNotFire,
  restoreConflict,
  shortcutChoicesFor,
} from "../../keymap/registry";
import {
  clearKeymapOverride,
  normalizeRemapKey,
  setKeymapOverride,
} from "../../keymap/remaps";
import { followCapsOf, planGoTo } from "../../presence/goToPlan";
import { selectPersonIdentities } from "../../presence/personIdentity";
import { sessionClientList } from "../../presence/roster";
import { useLivePresenceClients } from "../../presence/useLivePresenceClients";
import { recordRoomStatus, useRecordHostStore } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import { useOverlayLines } from "../../timeline/useShotLaneHeight";
import type { SessionClient } from "../../types/session";
import { toastCopy } from "../../utils/toastCatalog";
import { CommandPaletteView } from "./CommandPaletteView";
import { paletteCommands, paletteEntries } from "./commandPaletteRows";
import { readPaletteRecent, rememberPaletteRecent } from "./paletteRecent";
import { type PaletteEntry, paletteGestures } from "./paletteSearch";

const NO_CLIENTS: SessionClient[] = [];
const NO_PEOPLE: ReturnType<typeof selectPersonIdentities> = new Map();
const NO_GESTURES: readonly never[] = [];

function applyRemap(
  id: string,
  typed: string,
  scope?: "home",
): string | undefined {
  const key = normalizeRemapKey(typed);
  if (!key) {
    if (typed) {
      return toastCopy("palette.shortcutNoKey", typed);
    }
    const taken = restoreConflict(id);
    if (taken) {
      const listed = paletteCommands(buildCommandContext(), scope).some(
        (command) => command.id === taken.holder.id,
      );
      return toastCopy(
        listed ? "palette.restoreConflict" : "palette.restoreConflictUnlisted",
        taken.key,
        taken.holder.label,
      );
    }
    clearKeymapOverride(id);
    return undefined;
  }
  const conflict = remapConflict(id, key);
  if (conflict) {
    return toastCopy("palette.shortcutConflict", key, conflict.label);
  }
  if (!remapMayNotFire(id, key)) {
    setKeymapOverride(id, [key]);
    return undefined;
  }
  setKeymapOverride(id, keysWithDoubtfulRemap(id, key));
  const label = keymapCommandById(id)?.label ?? id;
  const chords = shortcutChoicesFor(id);
  const added = chords.at(-1) ?? key;
  const taken = chords.length === 1 ? restoreConflict(id) : undefined;
  return taken
    ? toastCopy(
        "palette.shortcutOnlyDoubtful",
        label,
        added,
        taken.key,
        taken.holder.label,
      )
    : toastCopy(
        "palette.shortcutMayNotFire",
        label,
        chords.slice(0, -1).join(" or "),
        added,
      );
}

/**
 * Command palette (Commands and shortcuts): every runnable catalog command,
 * searchable, with its keys. Open via ?, app menu → Help, or the header's
 * Commands and shortcuts button or its menu row. Rows are rebuilt each time it opens so their reasons match now.
 * On Home (`scope="home"`) it lists only the commands that make sense with no
 * project open, and opens on its Help group. A touch-capable device adds the
 * Gestures rows that work here: Home lists Home gestures. `homeRowLayout` says
 * whether Home is on its row layout, where a project swipes to Remove.
 */
export function CommandPalette({
  scope,
  homeRowLayout = false,
}: {
  scope?: "home";
  homeRowLayout?: boolean;
}) {
  const { commandPaletteOpen, setCommandPaletteOpen } = useDaw((s) => ({
    commandPaletteOpen: s.chrome.commandPaletteOpen,
    setCommandPaletteOpen: s.setCommandPaletteOpen,
  }));
  const touch = useTouchCapable();
  const shotRow = useOverlayLines() !== null;
  const shortTouch = useShortTouchScreen();
  // A remap writes localStorage only; this re-reads the shown key.
  const [, keymapChanged] = useReducer((n: number) => n + 1, 0);

  const {
    sessionClients,
    people,
    localClientId,
    followingClientId,
    project,
    projectPath,
    guestMode,
    shellBreakpoint,
    shareCapabilities,
    frozenReview,
    handheld,
  } = useDaw((s) => ({
    // The roster only feeds People rows, so a closed palette ignores presence frames.
    sessionClients: s.chrome.commandPaletteOpen
      ? sessionClientList(s.sessionClients)
      : NO_CLIENTS,
    people: s.chrome.commandPaletteOpen ? selectPersonIdentities(s) : NO_PEOPLE,
    localClientId: s.localClientId,
    followingClientId: s.followingClientId,
    project: s.project,
    projectPath: s.projectPath,
    guestMode: s.guestMode,
    shellBreakpoint: s.shellBreakpoint,
    shareCapabilities: s.shareCapabilities,
    frozenReview: s.frozenReview,
    handheld: s.handheldLandscape,
  }));
  const stage = useDawStore((s) => s.stage);
  const pointerKind = useDawStore((s) => s.pointerKind);
  // Values unused: separate selectors re-render on a switch between the two busy states.
  useDawStore((s) => s.rangeBusy);
  useDawStore((s) => s.joinMutationInFlight);
  useDawStore((s) => (s.chrome.commandPaletteOpen ? s.selection : null));
  useDawStore((s) => (s.chrome.commandPaletteOpen ? s.feedbackToast : null));
  useDawStore((s) => (s.chrome.commandPaletteOpen ? s.guestExportGate : null));
  useRecordHostStore(recordRoomStatus);
  useSyncExternalStore(subscribeStageHandoff, stageHandoffAction, () => null);
  const { others } = useLivePresenceClients(sessionClients, localClientId);
  const [recent, setRecent] = useState<string[]>([]);
  const [projects, setProjects] = useState<RecentProject[]>([]);
  const [wasOpen, setWasOpen] = useState(commandPaletteOpen);
  const hostLink = buildCommandContext().canManageProjects;

  // Read Recent in the render that opens the palette, so its first frame has it.
  if (commandPaletteOpen !== wasOpen) {
    setWasOpen(commandPaletteOpen);
    if (commandPaletteOpen) {
      setRecent(readPaletteRecent());
      setProjects([]);
    }
  }

  useEffect(() => {
    if (!commandPaletteOpen || !hostLink) {
      return;
    }
    // Projects are the host's recent list; a failed fetch leaves the group out.
    const controller = new AbortController();
    listRecentProjects(controller.signal)
      .then(setProjects)
      .catch(() => {
        if (!controller.signal.aborted) {
          setProjects([]);
        }
      });
    return () => controller.abort();
  }, [commandPaletteOpen, hostLink]);

  const gestures = useMemo(
    () =>
      touch
        ? paletteGestures(
            scope ?? "project",
            gestureNeeds(
              shellBreakpoint,
              {
                project,
                projectPath,
                guestMode,
                shareCapabilities,
                frozenReview,
                handheld,
                shotRow: shotRow && !shortTouch,
              },
              homeRowLayout,
            ),
          )
        : NO_GESTURES,
    [
      touch,
      scope,
      shellBreakpoint,
      project,
      projectPath,
      guestMode,
      shareCapabilities,
      frozenReview,
      handheld,
      shotRow,
      shortTouch,
      homeRowLayout,
    ],
  );

  let entries: PaletteEntry[] = [];
  if (commandPaletteOpen) {
    const caps = followCapsOf(guestMode, shellBreakpoint);
    const duration = project?.timeline_duration_sec ?? Number.NaN;
    entries = paletteEntries(buildCommandContext(), {
      chapters: project?.chapters ?? [],
      snapshots: project?.history.snapshots ?? [],
      projects,
      projectPath,
      people: others.map((c) => ({
        clientId: c.client_id,
        name: people.get(c.client_id)?.name ?? c.client_id,
        srName: people.get(c.client_id)?.srName ?? c.client_id,
        roleLabel: people.get(c.client_id)?.roleLabel ?? null,
        following: c.client_id === followingClientId,
        goTo: planGoTo(c, caps, duration, stage)?.moves ?? false,
      })),
    });
  }

  return (
    <CommandPaletteView
      open={commandPaletteOpen}
      focusSearchOnOpen={pointerKind !== "coarse"}
      showKeyHints={pointerKind !== "coarse"}
      entries={entries}
      gestures={gestures}
      recent={recent}
      onRunEntry={(entry: PaletteEntry) => {
        setRecent(rememberPaletteRecent(entry.id));
        setCommandPaletteOpen(false);
        // Re-check the command's gate now: the row was built when the palette opened.
        void runAndAnnounceRefusal(() =>
          execute(entry.commandId, entry.args),
        ).catch((error: unknown) =>
          announceFailure(
            COMMANDS[entry.commandId]?.label ?? entry.commandId,
            error,
          ),
        );
      }}
      commands={
        commandPaletteOpen ? paletteCommands(buildCommandContext(), scope) : []
      }
      leadGroup={scope === "home" ? "help" : undefined}
      onClose={() => setCommandPaletteOpen(false)}
      onRun={(id) => {
        setRecent(rememberPaletteRecent(id));
        // Close the modal before an anchored command card mounts.
        flushSync(() => setCommandPaletteOpen(false));
        void runAndAnnounceRefusal(() => executePointerCommand(id)).catch(
          (error: unknown) => announceFailure(COMMANDS[id]?.label ?? id, error),
        );
      }}
      onRemap={(id, typed) => {
        const notice = applyRemap(id, typed, scope);
        keymapChanged();
        if (notice) {
          useDawStore.getState().announceStatus(notice);
        }
        return notice;
      }}
    />
  );
}
