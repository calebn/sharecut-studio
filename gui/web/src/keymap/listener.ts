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
import { isImeKey } from "../utils/imeKey";
import { hasInlineConfirm } from "../utils/inlineConfirmGate";
import { latinKeyOf } from "./physicalKeys";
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

/** F8 goes to the message on screen, and ? opens the shortcuts, from anywhere. */
const KEPT_ON_A_CARD = new Set(["Escape", "F8", "?"]);

/**
 * Whether focus is on a card such as Speaker or Rename. The page behind it stays usable, so it
 * isn't modal, but a key pressed on the card means the card and never the selected track.
 */
function inAnchoredCard(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest(".ui-dialog-root--anchored") !== null
  );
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
 * (`isScrollRegionKey`), as do the camera video sheet's rows.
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
      if (isImeKey(e)) return;
      if (e.key === "Escape" && overlayOpen()) {
        if (!handedOnEscape(e) || !claimEscape(e)) return;
      }
      if (!KEPT_ON_A_CARD.has(e.key) && inAnchoredCard(e.target)) return;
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
          (latinKeyOf(e) ?? e.key).toLowerCase() === "q" &&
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

/** Keys that the focused button or link in the other window needs itself. */
function otherWindowKeepsKey(event: KeyboardEvent): boolean {
  if (event.key === "Tab") return true;
  const target = event.target as Partial<Element> | null;
  return (
    (event.key === "Enter" || event.key === " ") &&
    target?.closest?.("button, a") != null
  );
}

const CONTROL =
  "button, a, summary, input, [role='spinbutton'], [role='slider'], [role='separator'], [role='radio'], [role^='menuitem'], [role='option'], [role='tab'], [tabindex='0']";

/** Where a key from another window lands: where this page was left, but on no control, which would take it as its own. */
function keyLanding(): Element {
  const active = document.activeElement;
  if (!active || isTypingTarget(active)) return document.body;
  if (active === document.body || active.closest(".edit-picture")) {
    return document.querySelector("[data-takes-window-keys]") ?? document.body;
  }
  let at: Element | null = active;
  for (;;) {
    const control: Element | null = at?.closest(CONTROL) ?? null;
    if (!control) return at ?? document.body;
    at = control.parentElement;
  }
}

/**
 * The shortcuts work in a window that this page draws in too: its keys go on to
 * the listener above, and to the stage that this page was left on.
 */
export function passKeysFrom(view: Window): () => void {
  let left = document.activeElement;
  const enter = () => {
    left = document.activeElement;
  };
  /** A key from the window opened a field here, such as a comment's. */
  const typesHere = () =>
    document.activeElement !== left && isTypingTarget(document.activeElement);
  const pass = (event: KeyboardEvent) => {
    if (otherWindowKeepsKey(event)) return;
    if (typesHere() && event.key !== "Escape") {
      window.focus();
      return;
    }
    const { type, key, code, location, repeat } = event;
    const { shiftKey, ctrlKey, altKey, metaKey } = event;
    const taken = !keyLanding().dispatchEvent(
      new KeyboardEvent(type, {
        key,
        code,
        location,
        repeat,
        isComposing: isImeKey(event),
        shiftKey,
        ctrlKey,
        altKey,
        metaKey,
        modifierAltGraph: event.getModifierState("AltGraph"),
        bubbles: true,
        cancelable: true,
      }),
    );
    if (taken) event.preventDefault();
    if (typesHere()) window.focus();
  };
  // Lets go of a key held there, as when this page loses the focus.
  const blur = () => window.dispatchEvent(new Event("blur"));
  view.addEventListener("keydown", pass);
  view.addEventListener("keyup", pass);
  view.addEventListener("blur", blur);
  view.addEventListener("focus", enter);
  return () => {
    view.removeEventListener("keydown", pass);
    view.removeEventListener("keyup", pass);
    view.removeEventListener("blur", blur);
    view.removeEventListener("focus", enter);
  };
}
