import {
  type KeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type Ref,
  useEffect,
  useRef,
  useState,
} from "react";
import { useLongPress } from "../hooks/useLongPress";
import { Button, Menu, MenuItem } from "../ui";
import { isImeKey } from "../utils/imeKey";
import { isOff } from "../utils/isOff";
import { OverviewStrip } from "./OverviewStrip";
import { StatusPill } from "./StatusPill";
import { SystemIcon } from "./SystemIcon";
import type { StatusState } from "./statusText";
import { useSwipeReveal } from "./useSwipeReveal";

export type ProjectCardData = {
  id: string;
  name: string;
  /** Formatted by the caller: "52:10 · edited 2 h ago". */
  meta: string;
  /** Where the card opens: the stage its chip names. */
  stage: "record" | "prepare" | "review" | "edit" | "deliver";
  chip: { text: string; state: StatusState };
  /** Whole-episode peak heights, 0 to 1. */
  peaks: number[];
  /** The folder moved: the card offers Find… and Remove from list instead of opening. */
  folderMissing?: boolean;
};

/** What a card's menu can do besides open it; a card with none has no menu. */
export type ProjectCardActions = {
  onReveal: (id: string) => void;
  onDuplicate: (id: string) => void;
  /** Takes the card off the list. A reported "restored" means a refused removal's refresh found the row. */
  onRemove: (id: string) => void | Promise<"restored" | "done">;
};

type ProjectCardProps = {
  project: ProjectCardData;
  /** `card` 240 x 152, `row` 72 px (phone, Project menu). */
  variant?: "card" | "row";
  /** Roving tabindex: only the active card is in the tab order. */
  tabIndex?: 0 | -1;
  /** The card being opened: marked busy until the open settles. */
  busy?: boolean;
  onOpen: (id: string, stage: ProjectCardData["stage"]) => void;
  /** Find…, shown with Remove from list under the card when the folder is missing. */
  onFind?: (id: string) => void;
  actions?: Omit<ProjectCardActions, "onRemove"> & {
    onRemove: (id: string) => void;
  };
  onKeyDown?: (event: KeyboardEvent<HTMLButtonElement>) => void;
  onFocus?: () => void;
};

/** True for Shift+F10 or the Menu key without Alt/Ctrl/Meta or IME composition. */
function isContextMenuKey(event: KeyboardEvent<HTMLElement>): boolean {
  if (
    event.defaultPrevented ||
    isImeKey(event) ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey
  ) {
    return false;
  }
  return (event.key === "F10" && event.shiftKey) || event.key === "ContextMenu";
}

/**
 * One recent project: a single button named by the project, with its meta and
 * stage chip as the description. Wrap in `li`; arrows live in the list.
 */
function ProjectCard({
  project,
  variant = "card",
  tabIndex = 0,
  busy = false,
  onOpen,
  onFind,
  actions,
  onKeyDown,
  onFocus,
}: ProjectCardProps) {
  const missing = project.folderMissing === true;
  const chip = missing
    ? { text: "Folder moved", state: "needs-you" as const }
    : project.chip;
  const [menuOpen, setMenuOpen] = useState(false);
  const pointerType = useRef("");
  const cardRef = useRef<HTMLDivElement>(null);
  const swipe = useSwipeReveal(
    variant === "row" && actions !== undefined && !missing,
    cardRef,
  );
  const longPress = useLongPress(() => setMenuOpen(true));
  const remove = actions?.onRemove;
  const openMenuOnKey = (event: KeyboardEvent<HTMLButtonElement>): boolean => {
    if (!actions || menuOpen || !isContextMenuKey(event)) return false;
    event.preventDefault();
    event.stopPropagation();
    setMenuOpen(true);
    return true;
  };
  const handleCardKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (openMenuOnKey(event)) return;
    onKeyDown?.(event);
  };
  const menu = (
    <>
      {missing ? null : (
        <>
          <MenuItem
            onSelect={() => {
              setMenuOpen(false);
              onOpen(project.id, project.stage);
            }}
          >
            <SystemIcon name="arrow-right" size={16} />
            Open
          </MenuItem>
          <MenuItem
            onSelect={() => {
              setMenuOpen(false);
              actions?.onReveal(project.id);
            }}
          >
            <SystemIcon name="folder-open" size={16} />
            Reveal in folder
          </MenuItem>
          <MenuItem
            onSelect={() => {
              setMenuOpen(false);
              actions?.onDuplicate(project.id);
            }}
          >
            <SystemIcon name="copy" size={16} />
            Duplicate
          </MenuItem>
        </>
      )}
      <MenuItem
        onSelect={() => {
          setMenuOpen(false);
          remove?.(project.id);
        }}
      >
        <SystemIcon name="x" size={16} />
        Remove from list
      </MenuItem>
    </>
  );
  const openButton = (triggerRef?: Ref<HTMLButtonElement>) => (
    <button
      ref={triggerRef}
      type="button"
      className="sys-project-open"
      tabIndex={tabIndex}
      aria-disabled={missing || undefined}
      aria-busy={busy || undefined}
      data-project-open=""
      data-project-id={project.id}
      onClick={missing ? undefined : () => onOpen(project.id, project.stage)}
      onKeyDown={handleCardKeyDown}
      onFocus={onFocus}
    >
      <span className="sys-project-strip" aria-hidden="true">
        <OverviewStrip
          height={48}
          peaks={project.peaks}
          label={`${project.name} overview`}
        />
      </span>
      <span className="sys-project-name">{project.name}</span>
      <span className="sys-project-meta">{project.meta}</span>
      <span className="sys-project-chip">
        <StatusPill state={chip.state} text={chip.text} />
      </span>
    </button>
  );
  const forget =
    missing && remove ? (
      <Button
        variant="link"
        className="sys-project-forget"
        data-project-remove=""
        tabIndex={tabIndex}
        onClick={() => remove(project.id)}
        onKeyDown={handleCardKeyDown}
        onFocus={onFocus}
        aria-label={`Remove from list, ${project.name}`}
      >
        Remove from list
      </Button>
    ) : null;
  const find =
    missing && onFind ? (
      <Button
        className="sys-project-find"
        tabIndex={tabIndex}
        onClick={() => onFind(project.id)}
        onKeyDown={handleCardKeyDown}
        onFocus={onFocus}
        aria-label={`Find ${project.name}`}
      >
        Find…
      </Button>
    ) : null;
  const missingActions =
    forget || find ? (
      <div className="sys-project-missing-actions">
        {forget}
        {find}
      </div>
    ) : null;
  if (!actions) {
    return (
      <div
        className={`sys-project sys-project--${variant}`}
        data-busy={busy || undefined}
        data-missing={missing || undefined}
      >
        <div className="sys-project-slide">
          {openButton()}
          {missingActions}
        </div>
      </div>
    );
  }
  const press = (event: ReactPointerEvent<HTMLElement>) => {
    pointerType.current = event.pointerType;
    longPress.onPointerDown(event);
    swipe.handlers.onPointerDown(event);
  };
  return (
    <div
      className={`sys-project sys-project--${variant}`}
      data-busy={busy || undefined}
      data-missing={missing || undefined}
      data-revealed={(swipe.revealed && !missing) || undefined}
      ref={cardRef}
    >
      {variant === "row" && !missing ? (
        <button
          type="button"
          className="sys-project-remove"
          tabIndex={swipe.revealed ? 0 : -1}
          aria-label={`Remove from list, ${project.name}`}
          onClick={() => remove?.(project.id)}
          onKeyDown={(event) => {
            openMenuOnKey(event);
          }}
        >
          Remove from list
        </button>
      ) : null}
      <div
        className="sys-project-slide"
        data-dragging={swipe.dragging || undefined}
        style={swipe.style}
        onKeyDownCapture={() => {
          pointerType.current = "";
        }}
        onContextMenu={(event) => {
          event.preventDefault();
          if (pointerType.current !== "touch") setMenuOpen(true);
        }}
        onPointerDown={press}
        onPointerMove={(event) => {
          longPress.onPointerMove(event);
          swipe.handlers.onPointerMove(event);
        }}
        onPointerUp={(event) => {
          longPress.onPointerUp(event);
          swipe.handlers.onPointerUp(event);
        }}
        onPointerCancel={(event) => {
          longPress.onPointerCancel(event);
          swipe.handlers.onPointerCancel();
        }}
        onClickCapture={(event) => {
          longPress.onClickCapture(event);
          swipe.handlers.onClickCapture(event);
        }}
      >
        <Menu
          open={menuOpen}
          onOpenChange={setMenuOpen}
          label={`${project.name}: actions`}
          className="ui-menu-root sys-menu sys-project-menu"
          trigger={({ ref }) => openButton(ref)}
        >
          {menu}
        </Menu>
        {missingActions}
      </div>
    </div>
  );
}

export type ProjectCardListProps = {
  projects: readonly ProjectCardData[];
  variant?: "card" | "row";
  /** Names the list for assistive technology: "Recent episodes". */
  label: string;
  /** The id of the card being opened, if any. */
  busyId?: string;
  onOpen: (id: string, stage: ProjectCardData["stage"]) => void;
  onFind?: (id: string) => void;
  /** Right-click or long-press menu, and on a healthy row a swipe to Remove from list; a moved card also shows Remove from list. */
  actions?: ProjectCardActions;
};

/** Recent projects as a list with one tab stop and arrow, Home and End keys. */
export function ProjectCardList({
  projects,
  variant = "card",
  label,
  busyId,
  onOpen,
  onFind,
  actions,
}: ProjectCardListProps) {
  const [activeId, setActiveId] = useState<string | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const pendingRemoval = useRef<AbortController | null>(null);
  const [refused, setRefused] = useState<{
    id: string;
    fallback: HTMLButtonElement;
    guard: AbortController;
  } | null>(null);

  useEffect(() => () => pendingRemoval.current?.abort(), []);
  useEffect(() => {
    if (!refused || refused.guard.signal.aborted) return;
    const item = [
      ...(listRef.current?.querySelectorAll<HTMLButtonElement>(
        "[data-project-open]",
      ) ?? []),
    ].find((button) => button.dataset.projectId === refused.id);
    if (!item) return;
    const remove = item
      .closest("li")
      ?.querySelector<HTMLButtonElement>("[data-project-remove]");
    const ownsFocus = document.activeElement === refused.fallback;
    refused.guard.abort();
    if (ownsFocus && remove && !isOff(remove)) remove.focus();
  }, [projects, refused]);

  const found = projects.findIndex((project) => project.id === activeId);
  const current = found < 0 ? 0 : found;

  const move = (event: KeyboardEvent<HTMLButtonElement>) => {
    pendingRemoval.current?.abort();
    // Alt+Left is the browser's Back; modified arrows are not ours.
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
      return;
    const last = projects.length - 1;
    const keys: Record<string, number> = {
      ArrowRight: Math.min(current + 1, last),
      ArrowDown: Math.min(current + 1, last),
      ArrowLeft: Math.max(current - 1, 0),
      ArrowUp: Math.max(current - 1, 0),
      Home: 0,
      End: last,
    };
    const next = keys[event.key];
    const target = next === undefined ? undefined : projects[next];
    if (next === undefined || !target) return;
    event.preventDefault();
    setActiveId(target.id);
    listRef.current
      ?.querySelectorAll<HTMLButtonElement>("[data-project-open]")
      [next]?.focus();
  };

  const cardActions: ProjectCardProps["actions"] = actions && {
    ...actions,
    onRemove: (id) => {
      pendingRemoval.current?.abort();
      const index = projects.findIndex((project) => project.id === id);
      const next = projects[index + 1] ?? projects[index - 1];
      const origin = document.activeElement;
      const fromRemove =
        origin?.hasAttribute("data-project-remove") &&
        listRef.current?.contains(origin) &&
        origin.closest("li")?.querySelector<HTMLElement>("[data-project-open]")
          ?.dataset.projectId === id;
      setActiveId(next?.id ?? null);
      const outcome = actions.onRemove(id);
      if (!next) return;

      const guard = fromRemove && outcome ? new AbortController() : null;
      let fallback: HTMLButtonElement | undefined;
      if (guard) {
        pendingRemoval.current = guard;
        const stop = () => guard.abort();
        const options = { capture: true, signal: guard.signal };
        document.addEventListener(
          "focusin",
          (event) => {
            if (event.target !== fallback) stop();
          },
          options,
        );
        document.addEventListener("pointerdown", stop, options);
        window.addEventListener("blur", stop, { signal: guard.signal });
      }
      requestAnimationFrame(() => {
        if (guard?.signal.aborted) return;
        fallback = [
          ...(listRef.current?.querySelectorAll<HTMLButtonElement>(
            "[data-project-open]",
          ) ?? []),
        ].find((button) => button.dataset.projectId === next.id);
        fallback?.focus();
        if (!guard || !outcome) return;
        if (!fallback || document.activeElement !== fallback) {
          guard.abort();
          return;
        }
        const target = fallback;
        void outcome.then(
          (result) => {
            if (guard.signal.aborted) return;
            if (result === "restored")
              setRefused({ id, fallback: target, guard });
            else guard.abort();
          },
          () => guard.abort(),
        );
      });
    },
  };
  return (
    <ul
      ref={listRef}
      className={`sys-project-list sys-project-list--${variant}`}
      aria-label={label}
    >
      {projects.map((project, index) => (
        <li key={project.id}>
          <ProjectCard
            project={project}
            variant={variant}
            tabIndex={index === current ? 0 : -1}
            busy={project.id === busyId}
            onOpen={onOpen}
            onFind={onFind}
            actions={cardActions}
            onKeyDown={move}
            onFocus={() => setActiveId(project.id)}
          />
        </li>
      ))}
    </ul>
  );
}
