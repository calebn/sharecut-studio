import { useEffect } from "react";
import { COMMANDS } from "../commands/catalog";
import { focusComposerFromKey } from "../commands/composerFocus";
import { buildCommandContext, evaluateWhen } from "../commands/context";
import { execute } from "../commands/execute";
import { announceFailure } from "../commands/refusal";
import { useDawStore } from "../state/dawStore";
import { usesListenLayout } from "../state/stageRoutes";
import { RECORD_NO_PLAYER_REASON } from "../state/transportAvailability";
import {
  claimEscape,
  keymapHandoff,
  overlayOpen,
  subscribeModalOpen,
} from "../ui/modalGate";
import { hasInlineConfirm } from "../utils/inlineConfirmGate";
import {
  argsFromKeyEvent,
  ignoresKeyRepeat,
  matchKeymapCommands,
} from "./registry";
import {
  isButtonActivation,
  isChoiceControlArrow,
  isScrollRegionKey,
  isScrubValue,
  isSpacePlaysKey,
  isTypingTarget,
} from "./typing";

const QUIET_REFUSAL_MS = 2000;

const KEEPS_AFTER_CUT = new Set([
  "Tab",
  "Backspace",
  "Delete",
  "Shift",
  "Control",
  "Alt",
  "Meta",
  "CapsLock",
]);

function endsAfterCut(e: KeyboardEvent): void {
  const { afterCut, setAfterCut } = useDawStore.getState();
  if (!afterCut) return;
  if (KEEPS_AFTER_CUT.has(e.key) || (e.key === " " && e.shiftKey)) return;
  setAfterCut(null);
}

function handedOnEscape(e: KeyboardEvent): boolean {
  const handed = keymapHandoff();
  if (!handed?.length || isTypingTarget(e.target) || hasInlineConfirm()) {
    return false;
  }
  const ctx = buildCommandContext(e);
  return matchKeymapCommands(e).some((cmd) => {
    const def = COMMANDS[cmd.id];
    return (
      handed.includes(cmd.id) &&
      def !== undefined &&
      evaluateWhen(def.when, ctx).ok
    );
  });
}

/**
 * Sole window-level ShareCut Studio shortcut listener (governance choke-point).
 * Component-local Escape (e.g. BottomSheet) may use separate listeners —
 * see commands/governance.test.ts allowlist. One gate decides what runs while
 * an overlay is open (`keymapHandoff` in `ui/modalGate`): an open menu holds
 * every key; an open modal dialog holds every app shortcut but the ones it
 * hands on (C for a marker on the Record stage), so nothing runs behind an
 * in-app confirm. Native keys inside the dialog (typing in its field, Tab,
 * Enter on its buttons) are left to the browser.
 *
 * A Scrub value (a `[role="spinbutton"]` span, `isScrubValue`) owns every key
 * but Escape while it has focus, as a text field does. A radio keeps the bare
 * arrow keys and a SegmentedControl segment keeps Up and Down
 * (`isChoiceControlArrow`). A toast message that scrolls keeps its scroll keys
 * (`isScrollRegionKey`).
 *
 * When several keymap rows share a key (Backspace track or clip;
 * Escape follow or selection), try each match in the order
 * `SHARED_KEY_ORDER` declares and run the first whose when-clause passes.
 */
export function useDawKeymapListener(): void {
  useEffect(() => {
    let spaceTaken = false;
    let holdTimer: ReturnType<typeof setTimeout> | null = null;
    let holdKey = "";
    const cancelHold = () => {
      if (holdTimer) clearTimeout(holdTimer);
      holdTimer = null;
    };
    let held: { code: string; id: string } | null = null;
    const release = () => {
      if (!held) return;
      const { id } = held;
      held = null;
      void execute(id, { on: false }, { skipWhen: true });
    };
    const onBlur = () => {
      cancelHold();
      release();
      spaceTaken = false;
    };
    const onHidden = () => {
      if (document.visibilityState === "hidden") {
        release();
        spaceTaken = false;
      }
    };
    const onOverlay = () => {
      if (overlayOpen()) release();
    };
    const unsubscribeOverlay = subscribeModalOpen(onOverlay);
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() === holdKey) cancelHold();
      if (
        held &&
        (e.code === held.code ||
          (held.id === "video.previewAngle" && e.key === "Alt"))
      ) {
        release();
      }
      if (e.key !== " ") return;
      if (
        spaceTaken ||
        (isSpacePlaysKey(e) && matchKeymapCommands(e).length > 0)
      ) {
        e.preventDefault();
      }
      spaceTaken = false;
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === " " && !e.repeat) spaceTaken = false;
      if (e.isComposing || e.keyCode === 229) {
        return;
      }
      if (e.key === "Escape" && overlayOpen()) {
        if (!handedOnEscape(e) || !claimEscape(e)) return;
      }
      const handedOn = keymapHandoff();
      if (handedOn?.length === 0) {
        return;
      }
      endsAfterCut(e);
      if (
        isTypingTarget(e.target) ||
        (e.key !== "Escape" && isScrubValue(e.target)) ||
        isButtonActivation(e) ||
        isChoiceControlArrow(e) ||
        isScrollRegionKey(e)
      ) {
        return;
      }
      const bound = matchKeymapCommands(e);
      if (isSpacePlaysKey(e) && bound.length > 0) {
        e.preventDefault();
        spaceTaken = true;
      }
      const matches = bound.filter(
        (cmd) => handedOn == null || handedOn.includes(cmd.id),
      );
      if (!matches.length) {
        if (
          e.key.toLowerCase() === "q" &&
          !e.shiftKey &&
          !e.ctrlKey &&
          !e.metaKey &&
          !e.altKey &&
          !overlayOpen()
        ) {
          const ctx = buildCommandContext(e);
          if (
            ctx.guestMode !== null &&
            ctx.canComment &&
            ctx.stage === "review" &&
            ctx.shellBreakpoint !== "phone" &&
            !usesListenLayout(
              ctx.shellBreakpoint,
              ctx.guestMode,
              ctx.handheldLandscape,
            )
          ) {
            focusComposerFromKey();
          }
        }
        return;
      }
      const ctx = buildCommandContext(e);
      void (async () => {
        for (const cmd of matches) {
          const def = COMMANDS[cmd.id];
          if (!def) {
            continue;
          }
          const gate = evaluateWhen(def.when, ctx);
          if (!gate.ok) {
            if (def.announcesGate && ctx.hasProject && !e.repeat) {
              e.preventDefault();
              useDawStore
                .getState()
                .announceStatus(
                  gate.reason,
                  gate.quiet
                    ? { dwellMs: QUIET_REFUSAL_MS }
                    : { tone: "error" },
                );
              return;
            }
            continue;
          }
          e.preventDefault();
          if (e.key === " ") spaceTaken = true;
          if (ignoresKeyRepeat(e, cmd)) {
            return;
          }
          if (cmd.release) {
            if (e.repeat) return;
            // The newest key wins, so rolling from Alt+1 to Alt+2 keeps the preview.
            if (held && held.id !== cmd.id) release();
            held = { code: e.code, id: cmd.id };
            await execute(
              cmd.id,
              { ...argsFromKeyEvent(e, cmd.id), on: true },
              { ctx, skipWhen: true },
            );
            return;
          }
          if (cmd.holdMs) {
            if (!e.repeat && !holdTimer) {
              holdKey = e.key.toLowerCase();
              holdTimer = setTimeout(() => {
                holdTimer = null;
                if (!evaluateWhen(def.when, buildCommandContext()).ok) return;
                void execute(cmd.id, {}, { skipWhen: true });
              }, cmd.holdMs);
            }
            return;
          }
          let result: Awaited<ReturnType<typeof execute>>;
          try {
            result = await execute(cmd.id, argsFromKeyEvent(e, cmd.id), {
              ctx,
              skipWhen: true,
            });
          } catch (error) {
            announceFailure(def.label, error);
            return;
          }
          if (
            result.status === "disabled" &&
            !result.told &&
            result.reason === RECORD_NO_PLAYER_REASON
          ) {
            useDawStore
              .getState()
              .announceStatus(RECORD_NO_PLAYER_REASON, { toast: false });
          } else if (
            result.status === "disabled" &&
            !result.told &&
            (def.mutates || def.announcesRefusal)
          ) {
            useDawStore
              .getState()
              .announceStatus(
                result.reason,
                result.hint ? {} : { tone: "error" },
              );
          }
          return;
        }
      })();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    document.addEventListener("visibilitychange", onHidden);
    return () => {
      cancelHold();
      release();
      unsubscribeOverlay();
      window.removeEventListener("blur", onBlur);
      document.removeEventListener("visibilitychange", onHidden);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("keyup", onKeyUp);
    };
  }, []);
}
