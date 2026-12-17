import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { runPointerCommand } from "../../commands/pointer";
import { useRenameProject } from "../../hooks/useRenameProject";
import { useReviewPeaks } from "../../hooks/useReviewPeaks";
import { useReviewVersion } from "../../hooks/useReviewVersion";
import { type ThemePreference, useTheme } from "../../hooks/useTheme";
import { isTypingTarget } from "../../keymap/typing";
import {
  setShowOthersPointers,
  useShowOthersPointers,
} from "../../presence/pointerPreference";
import { shareTokenFromKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useReadsSavedCopy } from "../../state/savedCopy";
import { useShareName } from "../../state/shareName";
import { stageRoleOf } from "../../state/stageRoutes";
import {
  reportStorageFailure,
  reportStorageOk,
} from "../../state/storageHealth";
import { useDaw } from "../../state/useDaw";
import type { AppHeaderProps } from "../../system/AppHeader";
import { SHARED_AUDIO_UNAVAILABLE } from "../../utils/audioErrorLabel";
import { isHostRole } from "../../utils/can";
import {
  dismissEditStakes,
  EDIT_STAKES_TEXT,
  editStakesUp,
  markEditStakesSeen,
  subscribeEditStakes,
} from "../../utils/editStakes";
import { setRoleBubbleUp } from "../../utils/roleBubble";
import {
  markRoleHintSeen,
  ROLE_HINT_TEXT,
  roleHintOf,
  roleHintSeen,
} from "../../utils/roleHint";
import { announceAfterNextStatus } from "./announceAfterNextStatus";
import { useHistoryControls } from "./useHistoryControls";
import { useSaveIndicator } from "./useSaveIndicator";
import { useStageBarProps } from "./useStageBarProps";

const reloadPage = () => window.location.reload();

/** The Project menu rows the header reports, and the command each one runs. Help opens its sheet at the three rows. */
const MENU_COMMANDS: Record<string, string> = {
  projects: "project.home",
  settings: "settings.open",
  agent: "mcp.connect",
};

/** Closing the role hint is the guest's one settings write; a refusing browser is said so once. */
function keepSettingsOrSay(kept: boolean): void {
  if (kept) reportStorageOk("prefs");
  else
    reportStorageFailure(
      "prefs",
      new DOMException("This browser keeps no settings.", "SecurityError"),
    );
}

/**
 * Everything `AppHeader` needs from the app, except the people slot: title,
 * Save indicator, Undo and Redo, the Stage bar with its badges, Invite, search
 * and the Project menu. The Stage bar is left out for a link that has one stage.
 */
export function useHeaderProps(): Omit<
  AppHeaderProps,
  "peopleSlot" | "menuPeople"
> {
  const shareName = useShareName();
  const { name, guestMode, frozenReview, shell, sharedAudioUnavailable } =
    useDaw((s) => ({
      name: s.project?.meta.name ?? null,
      guestMode: s.guestMode,
      frozenReview: s.frozenReview,
      shell: s.shellBreakpoint,
      sharedAudioUnavailable: s.audioError === SHARED_AUDIO_UNAVAILABLE,
    }));
  const onRename = useRenameProject();
  const save = useSaveIndicator();
  const version = useReviewVersion();
  useReviewPeaks(version);
  const history = useHistoryControls();
  const stages = useStageBarProps();
  const { preference, setPreference } = useTheme();
  const showPointers = useShowOthersPointers();
  const savedCopy = useReadsSavedCopy();
  const role = stageRoleOf(guestMode);
  const host = isHostRole(role);
  const [dismissed, setDismissed] = useState<readonly string[]>([]);
  // The saved copy opens read-only whatever the link allows, so no role is
  // known to name or to explain.
  const showRole = !savedCopy;
  const token = useDawStore((s) => shareTokenFromKey(s.projectPath));
  const stakesRaised = useSyncExternalStore(subscribeEditStakes, editStakesUp);
  const hint = host ? null : roleHintOf(role, frozenReview);
  const roleHintUp =
    hint !== null && !dismissed.includes(hint) && !roleHintSeen(hint);
  const hintKind = roleHintUp ? "role" : "stakes";
  const hintText =
    hint !== null && roleHintUp ? ROLE_HINT_TEXT[hint] : EDIT_STAKES_TEXT;
  const hintShown = showRole && (roleHintUp || stakesRaised);
  useEffect(() => {
    setRoleBubbleUp(hintShown && !sharedAudioUnavailable);
    return () => setRoleBubbleUp(false);
  }, [hintShown, sharedAudioUnavailable]);
  const sharingPaused = version?.sharingPaused === true;
  const guest: AppHeaderProps["guest"] = host
    ? undefined
    : {
        version: version?.label ?? "Shared link",
        followsLatest: version?.followsLatest,
        sharingPaused,
        update:
          version?.changed && !sharingPaused
            ? {
                id: version.versionId,
                label: version.label,
                onListen: reloadPage,
              }
            : undefined,
        role: showRole ? role : undefined,
        compact: shell === "phone",
        hint: showRole
          ? {
              kind: hintKind,
              text: hintText,
              explanation: hint === null ? undefined : ROLE_HINT_TEXT[hint],
              shown: hintShown,
              deferAutomatic: sharedAudioUnavailable,
              onDismiss: () => {
                if (hintKind === "role" && hint !== null) {
                  keepSettingsOrSay(markRoleHintSeen(hint));
                  setDismissed((current) => [...current, hint]);
                } else {
                  markEditStakesSeen(token);
                  dismissEditStakes();
                }
              },
              escapeYields: (event) =>
                useDawStore.getState().feedbackToast !== null &&
                !isTypingTarget(event.target),
              // The frame's one polite live region says it; a toast would repeat the bubble.
              // The reminder rises as the edit lands, ahead of the edit's own status, which would replace it.
              onShown: () =>
                hintKind === "stakes"
                  ? announceAfterNextStatus(hintText)
                  : useDawStore
                      .getState()
                      .announceStatus(hintText, { toast: false }),
            }
          : undefined,
      };
  const onMenuCommand = useCallback((command: string) => {
    if (command === "help") {
      useDawStore.getState().setHelpDialogOpen(true, "menu");
      return;
    }
    const id = MENU_COMMANDS[command];
    if (id) runPointerCommand(id);
  }, []);
  const onHistory = useCallback(
    () => useDawStore.getState().setOpenSheet("history"),
    [],
  );
  return {
    title: name?.trim() ? name : (shareName ?? (host ? "Project" : "Episode")),
    loading: name === null,
    save: save ?? undefined,
    stages,
    guest,
    canUndo: history.history?.canUndo ?? false,
    canRedo: history.history?.canRedo ?? false,
    undoReason: history.history?.undoReason,
    undoStep: history.history?.undoStep,
    redoReason: history.history?.redoReason,
    onUndo: history.onUndo,
    onRedo: history.onRedo,
    onInvite: () => runPointerCommand("share.manage"),
    onPalette: () => runPointerCommand("ui.toggleCommandPalette"),
    onRename: host ? onRename : undefined,
    onHistory: history.history ? onHistory : undefined,
    appearance: {
      value: preference,
      onChange: (value: ThemePreference) => setPreference(value),
    },
    pointers: { show: showPointers, onChange: setShowOthersPointers },
    onMenuCommand,
  };
}
