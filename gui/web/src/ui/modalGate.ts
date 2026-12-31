/**
 * The one gate every overlay registers with: `useDialogModal` (modal dialogs
 * and peek sheets) and `useMenuKeyboard` (menus). The stack is non-reactive,
 * innermost last; `subscribeModalOpen` lets a view follow whether a modal is
 * open (`useModalOpen`). Escape and entry focus belong to the innermost
 * one: an in-app confirm over the Inspector sheet closes only the confirm.
 *
 * The keymap asks one question, `keymapHandoff`. An open menu holds every
 * app shortcut. So does an open modal dialog, as the browser's own `confirm()`
 * did: the Daw keymap runs nothing behind it (no Mod+Z undoing an edit behind
 * "Find more again?"), except the shortcuts the innermost modal hands
 * on, such as Undo and Redo from the full-screen Inspector.
 */
type Layer = {
  readonly modal: boolean;
  /** Keymap command ids this modal lets through while it is innermost. */
  readonly shortcuts: readonly string[];
  readonly takeEntryFocus: () => void;
  readonly stackRank: number;
  readonly stackKey: string | undefined;
  readonly panel?: HTMLElement | null;
};

const layers: Layer[] = [];
let openMenus = 0;
const modalListeners = new Set<() => void>();
/** Holds a sheet's place while it remounts, not after it closed (`closeOverlay`). */
const rankByStackKey = new Map<string, number>();
let nextRank = 1;

type InertEntry = {
  readonly owners: Set<symbol>;
  readonly initialInert: boolean;
};

const inertEntries = new WeakMap<HTMLElement, InertEntry>();
const COVER_TOKEN = Symbol("modal-gate-cover");

/**
 * Ref-counted `inert` lock on `el`. Captures the element's initial `inert`
 * state when the first owner acquires it and restores that state only when the
 * last owner releases it.
 */
export function acquireInert(el: HTMLElement, token: symbol): void {
  let entry = inertEntries.get(el);
  if (!entry) {
    entry = { owners: new Set(), initialInert: Boolean(el.inert) };
    inertEntries.set(el, entry);
  }
  entry.owners.add(token);
  el.inert = true;
}

export function releaseInert(el: HTMLElement, token: symbol): void {
  const entry = inertEntries.get(el);
  if (!entry || !entry.owners.delete(token)) {
    return;
  }
  if (entry.owners.size === 0) {
    inertEntries.delete(el);
    el.inert = entry.initialInert;
  }
}

function syncCoveredModals(): void {
  const topModal = layers.findLast((layer) => layer.modal);
  for (const layer of layers) {
    if (!layer.modal || !layer.panel) {
      continue;
    }
    const covered =
      layer !== topModal &&
      topModal != null &&
      (!topModal.panel || !layer.panel.contains(topModal.panel));
    if (covered) {
      acquireInert(layer.panel, COVER_TOKEN);
    } else {
      releaseInert(layer.panel, COVER_TOKEN);
    }
  }
}

function stackRankFor(modal: boolean, stackKey: string | undefined): number {
  if (modal) {
    return Number.POSITIVE_INFINITY;
  }
  if (stackKey) {
    const existing = rankByStackKey.get(stackKey);
    if (existing !== undefined) {
      return existing;
    }
    const rank = nextRank;
    nextRank += 1;
    rankByStackKey.set(stackKey, rank);
    return rank;
  }
  const rank = nextRank;
  nextRank += 1;
  return rank;
}

/**
 * Register an overlay as it opens; pass the result to `closeOverlay`.
 */
export function openOverlay(
  modal: boolean,
  shortcuts: readonly string[] = [],
  takeEntryFocus: () => void = () => undefined,
  stackKey?: string,
  panel?: HTMLElement | null,
): Layer {
  const stackRank = stackRankFor(modal, stackKey);
  const layer = {
    modal,
    shortcuts,
    takeEntryFocus,
    stackRank,
    stackKey,
    panel,
  };
  if (modal) {
    layers.push(layer);
    syncCoveredModals();
    notifyModalListeners();
    return layer;
  }
  const insertAt = layers.findIndex((open) => open.stackRank > stackRank);
  layers.splice(insertAt >= 0 ? insertAt : layers.length, 0, layer);
  return layer;
}

export function closeOverlay(layer: Layer): void {
  const index = layers.lastIndexOf(layer);
  if (index >= 0) layers.splice(index, 1);
  if (layer.modal) {
    if (layer.panel) {
      releaseInert(layer.panel, COVER_TOKEN);
    }
    syncCoveredModals();
    notifyModalListeners();
  }
  const { stackKey } = layer;
  if (layer.modal || !stackKey) return;
  // A remount opens it again before this runs. A sheet that is really closed is
  // drawn over the others when it opens again, so it has to get the keys too.
  queueMicrotask(() => {
    if (!layers.some((open) => open.stackKey === stackKey)) {
      rankByStackKey.delete(stackKey);
    }
  });
}

/** Call as a menu opens (true) and closes (false). */
export function noteMenuOpen(open: boolean): void {
  openMenus = open ? openMenus + 1 : Math.max(0, openMenus - 1);
}

/** True while a menu is open; a menu owns Escape before any dialog. */
export function menuOpen(): boolean {
  return openMenus > 0;
}

function notifyModalListeners(): void {
  for (const listener of modalListeners) listener();
}

/** True while a modal dialog is open (a snapshot for `useModalOpen`). */
export function modalOpen(): boolean {
  return layers.some((layer) => layer.modal);
}

export function innermostModalPanel(): HTMLElement | null {
  return layers.findLast((layer) => layer.modal)?.panel ?? null;
}

export function subscribeModalOpen(listener: () => void): () => void {
  modalListeners.add(listener);
  return () => {
    modalListeners.delete(listener);
  };
}

/** True when `layer` is the innermost open overlay (it owns Escape). */
export function isInnermostOverlay(layer: Layer): boolean {
  return layers.at(-1) === layer;
}

/** True while any overlay is open (menu, dialog or sheet); each owns Escape. */
export function overlayOpen(): boolean {
  return openMenus > 0 || layers.length > 0;
}

const claimedEscapes = new WeakSet<Event>();

/**
 * True for the first overlay to ask about this Escape. Listeners run in the
 * order their overlays mounted, which a remount can invert, and the innermost
 * overlay may close (and leave the stack) before the next listener runs: that
 * one must not take the same keypress.
 */
export function claimEscape(event: Event): boolean {
  if (claimedEscapes.has(event)) return false;
  claimedEscapes.add(event);
  return true;
}

export function focusInnermostOverlay(): void {
  layers.at(-1)?.takeEntryFocus();
}

/**
 * The keymap commands that may run now: none while a menu is open, the
 * innermost open modal's handoff list (often none) while a dialog is, or null
 * while no overlay holds the keymap and every shortcut runs.
 */
export function keymapHandoff(): readonly string[] | null {
  if (openMenus > 0) return [];
  return layers.findLast((layer) => layer.modal)?.shortcuts ?? null;
}
