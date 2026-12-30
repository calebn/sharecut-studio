import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useEffectEvent,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { ThemePreference } from "../hooks/useTheme";
import type { StageId } from "../types/stage";
import {
  Avatar,
  BrandSymbol,
  Dialog,
  Menu,
  MenuItem,
  MenuSection,
  useOutsidePointerDown,
  useResizeObserver,
} from "../ui";
import { useMenuClose } from "../ui/menuClose";
import { rootFontPx } from "../ui/rootFont";
import { tip } from "../ui/tip";
import { roleCan } from "../utils/can";
import { AppearanceControl } from "./AppearanceControl";
import { AppMenuItems } from "./AppMenuItems";
import { CoachTip } from "./CoachTip";
import { HistoryButtons, type HistoryButtonsProps } from "./HistoryButtons";
import type { SystemIconName } from "./icons";
import { type LinkRole, ROLES } from "./linkRoles";
import { RenameProjectPopover } from "./RenameProjectPopover";
import { RoleChip } from "./RoleChip";
import { SaveIndicator, type SaveIndicatorProps } from "./SaveIndicator";
import { StageBar, type StageBarProps } from "./StageBar";
import { StageMenu } from "./StageMenu";
import { SystemIcon } from "./SystemIcon";
import { ROOT_ATTRIBUTES } from "./useBarFit";
import { useActingKeyDown } from "./useCoachTip";
import { useRem } from "./useRem";
import { useStageLabelFit } from "./useStageLabelFit";
import { VerbButton } from "./VerbButton";
import { type NewVersionUpdate, VersionLine } from "./VersionLine";
import { stageLabel } from "./verbs";

export type HeaderPerson = { name: string; colorIndex?: number };

export type AppHeaderProps = HistoryButtonsProps & {
  title: string;
  /** The open stage, named ahead of the title in the hidden h1. */
  stage?: StageId;
  /** Omitted when there is nothing to say yet, or for a guest: no light is better than a wrong one. */
  save?: SaveIndicatorProps;
  /** Omitted when the header has no Stage bar (Record guests). */
  stages?: StageBarProps;
  people?: readonly HeaderPerson[];
  /** The app's own people control (Follow, Go to). Replaces the static list. */
  peopleSlot?: ReactNode;
  /** The People rows (Follow) in the Project menu, for a window too short for the header's right side. */
  menuPeople?: ReactNode;
  followPillSlot?: ReactNode;
  /** A short window folds the tab bar and the Edit tools into the header: the Tools button goes here. */
  toolsSlot?: ReactNode;
  /** The window is short: the Stage menu and the Tools slot show, because the tab bar and the Edit rows are folded in. */
  compact?: boolean;
  /**
   * The Stage bar is not in the header while it is compact (the phone: the tab
   * bar is folded in), so the Stage menu lists the stages. Off the phone the bar
   * stays, and the menu holds only what the right side held. Default true.
   */
  stagesInMenu?: boolean;
  /** A guest: the title gets a second line with the version and a Role chip. A saved copy has no role to show. */
  guest?: {
    version: string;
    /** True: the link plays whatever version is current. False: pinned. Omitted: not known yet. */
    followsLatest?: boolean;
    /** Whether the host paused live updates on an unpinned live link. */
    sharingPaused?: boolean;
    /** A following link's host published: shows the New version pill. */
    update?: NewVersionUpdate;
    role?: LinkRole;
    compact?: boolean;
    hint?: {
      /** The sentence the bubble carries: the first-visit one (the default), or the Editor's reminder that an edit is everyone's. */
      kind?: "role" | "stakes";
      text: string;
      /** What the role dialog says when it is not the bubble's sentence (the reminder is not the role's explanation). */
      explanation?: string;
      shown: boolean;
      deferAutomatic?: boolean;
      onDismiss: () => void;
      /** Called once when the automatic hint appears, so the sentence can be said. */
      onShown?: () => void;
      /** Escape leaves the bubble up for this key, because it has a nearer thing to close. */
      escapeYields?: (event: KeyboardEvent) => boolean;
    };
  };
  /** Theme row at the bottom of the Project menu (a guest's own menu). */
  appearance?: {
    value: ThemePreference;
    onChange: (value: ThemePreference) => void;
  };
  /**
   * A guest's own Show other people's pointers row, beside Appearance (hosts
   * have it in Settings, which a link cannot open).
   */
  pointers?: {
    show: boolean;
    onChange: (show: boolean) => void;
  };
  /** The phone Editor has the history pair in the Player. */
  historyInPlayer?: boolean;
  onInvite?: () => void;
  onPalette?: () => void;
  /**
   * "Rename project" in the Project menu opens a card with the name; Enter
   * applies the trimmed name. A rejection keeps the card open with its reason.
   * Left out (a guest, or a project that cannot be renamed), the row is absent.
   */
  onRename?: (name: string) => void | Promise<void>;
  onMenuCommand?: (command: string) => void;
};

const MAX_AVATARS = 3;

function RoleHint({
  guest,
  role,
}: {
  guest: NonNullable<AppHeaderProps["guest"]>;
  role: LinkRole;
}) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const outsideRef = useRef<HTMLSpanElement>(null);
  const panelId = useId();
  const eligible = guest.hint?.shown ?? false;
  const [automaticOffered, setAutomaticOffered] = useState(eligible);
  const [manualOpen, setManualOpen] = useState(false);
  if (!eligible && automaticOffered) setAutomaticOffered(false);
  const kind = guest.hint?.kind ?? "role";
  // The first-visit sentence is only offered at mount; the reminder can be raised later.
  const [shownKind, setShownKind] = useState(eligible ? kind : "role");
  if (eligible && kind !== shownKind) {
    setShownKind(kind);
    setAutomaticOffered(true);
    setManualOpen(false);
  }
  const label = ROLES.find((entry) => entry.id === role)?.label ?? role;
  const automaticVisible =
    eligible && automaticOffered && !manualOpen && !guest.hint?.deferAutomatic;

  const dismissAutomatic = () => {
    if (!automaticVisible) return;
    setAutomaticOffered(false);
    guest.hint?.onDismiss();
  };
  const dismissAutomaticFromTip = () => {
    dismissAutomatic();
    triggerRef.current?.focus({ preventScroll: true });
  };
  useOutsidePointerDown({
    liveRefs: [outsideRef],
    onOutside: dismissAutomatic,
    enabled: automaticVisible,
    capture: true,
    events: ["pointerdown", "click"],
  });
  // The next key closes it and still does its job. Enter and Space on the X or
  // the Role button are those controls' own clicks, which close it themselves.
  useActingKeyDown(automaticVisible, (event) => {
    const inside =
      event.target instanceof Node &&
      (outsideRef.current?.contains(event.target) ?? false);
    if (event.key === "Escape") {
      if (guest.hint?.escapeYields?.(event)) return;
      dismissAutomatic();
      // The X is about to unmount: keep focus on the control that stays.
      if (inside) triggerRef.current?.focus({ preventScroll: true });
    } else if (!inside) {
      dismissAutomatic();
    }
  });
  const announced = useRef<string | null>(null);
  const announce = useEffectEvent(() => guest.hint?.onShown?.());
  useEffect(() => {
    if (!automaticVisible || announced.current === kind) return;
    // Once per sentence, though development runs this effect twice.
    announced.current = kind;
    announce();
  }, [automaticVisible, kind]);

  const chip = <RoleChip access={role} compact={guest.compact} />;
  if (!guest.hint) return chip;

  return (
    <>
      <span ref={outsideRef} className="sys-role-hint">
        <CoachTip
          edge
          text={guest.hint.text}
          shown={automaticVisible}
          onDismiss={dismissAutomaticFromTip}
          onPress={dismissAutomatic}
        >
          <span aria-hidden="true" />
        </CoachTip>
        <button
          ref={triggerRef}
          type="button"
          className="sys-role-trigger"
          aria-label={`Explain ${label} role`}
          aria-haspopup="dialog"
          aria-expanded={manualOpen}
          aria-controls={manualOpen ? panelId : undefined}
          onClick={() => {
            if (automaticVisible) {
              dismissAutomatic();
              return;
            }
            if (!manualOpen) triggerRef.current?.focus({ preventScroll: true });
            setManualOpen(!manualOpen);
          }}
        >
          {chip}
        </button>
      </span>
      <Dialog
        outsideDismissal="preserve-focus"
        open={manualOpen}
        onClose={() => setManualOpen(false)}
        title={`${label} role`}
        panelId={panelId}
        anchor={{
          reason: "The guest role explanation stays beside its header control.",
          ref: triggerRef,
        }}
      >
        {guest.hint.explanation ?? guest.hint.text}
      </Dialog>
    </>
  );
}

function Row({ icon, children }: { icon: SystemIconName; children: string }) {
  return (
    <>
      <SystemIcon name={icon} size={16} />
      {children}
    </>
  );
}

function AppearanceSection({
  value,
  onChange,
}: NonNullable<AppHeaderProps["appearance"]>) {
  return (
    <MenuSection label="Appearance">
      {/* Radios keep the menu open so the themes can be compared in place. */}
      <AppearanceControl value={value} onChange={onChange} variant="menu" />
    </MenuSection>
  );
}

/**
 * Settings › Show other people's pointers for a link, which cannot open
 * Settings. A checkbox row that keeps the menu open, like the theme radios.
 */
function PointersSection({
  show,
  onChange,
}: NonNullable<AppHeaderProps["pointers"]>) {
  return (
    <MenuSection label="Collaboration">
      <MenuItem checkbox checked={show} onSelect={() => onChange(!show)}>
        Show other people's pointers
      </MenuItem>
    </MenuSection>
  );
}

/**
 * A link has no Project menu, so its theme choice, and whether it sees other
 * people's pointers, live in a menu of their own.
 */
function GuestAppearanceMenu({
  appearance,
  pointers,
}: {
  appearance: NonNullable<AppHeaderProps["appearance"]>;
  pointers?: AppHeaderProps["pointers"];
}) {
  const [open, setOpen] = useState(false);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label="Appearance"
      className="ui-menu-root sys-menu"
      trigger={(props) => (
        <button
          type="button"
          className="sys-icon-btn"
          aria-label="Appearance"
          {...props}
          {...tip("Appearance")}
        >
          <SystemIcon name="sun-moon" size={16} />
        </button>
      )}
    >
      <AppearanceSection {...appearance} />
      {pointers ? <PointersSection {...pointers} /> : null}
    </Menu>
  );
}

function OverlayMenuItem({
  onSelect,
  children,
}: {
  onSelect: () => void;
  children: ReactNode;
}) {
  const closeMenu = useMenuClose();
  return (
    <MenuItem
      onSelect={() => {
        closeMenu();
        onSelect();
      }}
    >
      {children}
    </MenuItem>
  );
}

function ProjectMenu({
  title,
  appearance,
  onCommand,
  onInvite,
  onPalette,
  onRename,
  people,
}: Pick<
  AppHeaderProps,
  "title" | "appearance" | "onInvite" | "onPalette" | "onRename"
> & {
  people?: ReactNode;
  onCommand?: (command: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const projectButton = useRef<HTMLButtonElement | null>(null);
  const run = (command: string) => () => {
    setOpen(false);
    onCommand?.(command);
  };
  return (
    <>
      <Menu
        open={open}
        onOpenChange={setOpen}
        label="Project menu"
        className="ui-menu-root sys-menu sys-header-menu"
        trigger={({ ref, ...props }) => (
          <button
            type="button"
            className="sys-header-project"
            data-app-menu
            {...props}
            ref={(node) => {
              ref(node);
              projectButton.current = node;
            }}
          >
            <BrandSymbol className="sys-header-symbol" />
            <span className="sys-header-title">{title}</span>
          </button>
        )}
      >
        {onRename ? (
          <MenuItem
            onSelect={() => {
              setOpen(false);
              setRenaming(true);
            }}
          >
            <Row icon="text-cursor-input">Rename project</Row>
          </MenuItem>
        ) : null}
        <MenuItem onSelect={run("projects")}>
          <Row icon="folder-open">All projects</Row>
        </MenuItem>
        {/* In a window too short for the header's right side, these stay reachable. */}
        {onInvite ? (
          <MenuItem
            onSelect={() => {
              setOpen(false);
              onInvite();
            }}
          >
            <Row icon="user-plus">Invite</Row>
          </MenuItem>
        ) : null}
        {onPalette ? (
          <MenuItem
            onSelect={() => {
              setOpen(false);
              onPalette();
            }}
          >
            <Row icon="search">Commands and shortcuts</Row>
          </MenuItem>
        ) : null}
        {people}
        <AppMenuItems onSelect={(row) => run(row)()} />
        {appearance ? <AppearanceSection {...appearance} /> : null}
      </Menu>
      {onRename ? (
        <RenameProjectPopover
          open={renaming}
          name={title}
          anchorRef={projectButton}
          onRename={onRename}
          onClose={() => setRenaming(false)}
        />
      ) : null}
    </>
  );
}

/** The header width (rem) at and under which its right side gives way (system.css). */
const RIGHT_SIDE_MIN_REM = 20;

const PHONE_RIGHT_FOLD_REM = 36;

/**
 * Whether the header is too narrow for its right side. The side is not
 * rendered then, so a control the layout hides is not left in the tree.
 * Recomputes on host resize AND whenever the root font size changes (text zoom,
 * dynamic style/class updates, or font load) so `rightGivesWay` never goes
 * stale when the header's pixel width stays fixed.
 */
function useNarrowHeader(host: RefObject<HTMLElement | null>): {
  narrow: boolean;
  phoneFold: boolean;
} {
  const [narrow, setNarrow] = useState(false);
  const [phoneFold, setPhoneFold] = useState(false);
  const observedWidthRef = useRef(0);
  const rem = useRem(host);

  const measure = useCallback(
    (observedWidth?: number) => {
      if (observedWidth !== undefined) {
        observedWidthRef.current = observedWidth;
      }
      const domWidth = host.current?.getBoundingClientRect().width ?? 0;
      const width = domWidth > 0 ? domWidth : observedWidthRef.current;
      const next = width > 0 && width <= RIGHT_SIDE_MIN_REM * rootFontPx();
      setNarrow((prev) => (prev === next ? prev : next));
      const fold =
        width > 0 &&
        document.documentElement.dataset.shell === "phone" &&
        width <= PHONE_RIGHT_FOLD_REM * rootFontPx();
      setPhoneFold((prev) => (prev === fold ? prev : fold));
    },
    [host],
  );

  useResizeObserver(host, (entries) => {
    const entry = entries.find((item) => item.target === host.current);
    measure(entry?.contentRect?.width);
  });

  useLayoutEffect(() => {
    if (rem > 0) measure();
  }, [rem, measure]);

  useLayoutEffect(() => {
    if (typeof MutationObserver === "undefined") return;
    const again = () => measure();
    const root = new MutationObserver(again);
    root.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ROOT_ATTRIBUTES,
    });
    const fonts = document.fonts;
    let live = true;
    void fonts?.ready.then(() => {
      if (live) again();
    });
    fonts?.addEventListener?.("loadingdone", again);
    return () => {
      live = false;
      root.disconnect();
      fonts?.removeEventListener?.("loadingdone", again);
    };
  }, [measure]);

  return { narrow, phoneFold };
}

/**
 * The 48 px App header (44 on phone, by container width). Left: Project menu,
 * Save indicator, Undo and Redo. Center: the Stage bar. Right: people, Invite,
 * Commands and shortcuts. Below 40rem (the phone) the Stage bar hides, because the phone has
 * the tab bar, people shrink to one avatar and a count, and the Save indicator
 * shrinks to its glyph.
 */
export function AppHeader({
  title,
  stage,
  save,
  stages,
  people = [],
  peopleSlot,
  followPillSlot,
  menuPeople,
  toolsSlot,
  compact = false,
  stagesInMenu = true,
  guest,
  appearance,
  pointers,
  loading = false,
  historyInPlayer = false,
  canUndo = true,
  canRedo = true,
  undoReason,
  undoStep,
  redoReason,
  onUndo,
  undoHint,
  onRedo,
  onInvite,
  onPalette,
  onRename,
  onHistory,
  onMenuCommand,
}: AppHeaderProps) {
  const shown = people.slice(0, MAX_AVATARS);
  const extra = people.length - shown.length;
  const guestCanEdit = guest?.role !== undefined && roleCan(guest.role, "edit");
  const canEdit = !guest || guestCanEdit;
  // Inviting is the host's: a link of any role cannot share the project.
  const canInvite = !guest;
  const host = useRef<HTMLElement>(null);
  const { narrow, phoneFold } = useNarrowHeader(host);
  const returnFocusToHeader = () => {
    const root = host.current;
    if (!root) return;
    const target =
      root.querySelector<HTMLElement>(".sys-header-project") ??
      Array.from(
        root.querySelectorAll<HTMLElement>(
          "button:not(:disabled, [aria-disabled='true']), a[href]",
        ),
      ).find((node) => !node.closest(".sys-save"));
    target?.focus({ preventScroll: true });
  };
  useStageLabelFit(host);
  const editorOnPhone = guestCanEdit && guest.compact === true;
  const rightGivesWay = narrow || compact || editorOnPhone;
  const rightFolded = rightGivesWay || (phoneFold && !guest);
  // A phone has no Esc, so the header keeps a button that stops following.
  const keepsFollowPill =
    phoneFold && !guest && !rightGivesWay && Boolean(followPillSlot);
  // What the right side holds moves into the Stage menu while it gives way, so
  // a link with no Project menu (a Viewer or Commenter) keeps Follow and search.
  const extras = rightGivesWay ? (
    <>
      {menuPeople}
      {onPalette ? (
        <OverlayMenuItem onSelect={() => onPalette()}>
          <Row icon="search">Commands and shortcuts</Row>
        </OverlayMenuItem>
      ) : null}
      {canInvite && onInvite ? (
        <OverlayMenuItem onSelect={() => onInvite()}>
          <Row icon="user-plus">Invite</Row>
        </OverlayMenuItem>
      ) : null}
      {guest && appearance ? <AppearanceSection {...appearance} /> : null}
      {narrow && guest && canEdit && !historyInPlayer ? (
        <MenuItem
          onSelect={() => onRedo?.()}
          disabledReason={canRedo ? undefined : (redoReason ?? "")}
        >
          <Row icon="redo-2">Redo</Row>
        </MenuItem>
      ) : null}
      {guest && pointers ? <PointersSection {...pointers} /> : null}
    </>
  ) : undefined;
  return (
    <header
      ref={host}
      className="sys-app-header-host"
      aria-busy={loading || undefined}
    >
      <h1 className="sr-only">
        {stage ? `${stageLabel(stage)} - ${title}` : title}
      </h1>
      <div
        className="sys-app-header"
        data-player-history={historyInPlayer || undefined}
        data-right-folded={rightFolded || undefined}
        data-project-unavailable={
          (save?.state === "failed" &&
            save.failure === "project-unavailable") ||
          undefined
        }
      >
        <div className="sys-header-left">
          {guest ? (
            <div className="sys-header-guest">
              <span className="sys-header-title" dir="auto" aria-hidden="true">
                {title}
              </span>
              <span className="sys-header-sub">
                <VersionLine
                  label={guest.version}
                  followsLatest={guest.followsLatest}
                  sharingPaused={guest.sharingPaused}
                  update={guest.update}
                />
                {guest.role ? (
                  <RoleHint key={guest.role} guest={guest} role={guest.role} />
                ) : null}
              </span>
            </div>
          ) : (
            <ProjectMenu
              title={title}
              appearance={appearance}
              onCommand={onMenuCommand}
              onInvite={canInvite ? onInvite : undefined}
              onPalette={onPalette}
              onRename={onRename}
              people={menuPeople}
            />
          )}
          {loading || !save ? null : (
            <SaveIndicator
              {...save}
              quietWhenSaved={!canEdit}
              returnFocusTo={returnFocusToHeader}
            />
          )}
          {canEdit && !historyInPlayer ? (
            <HistoryButtons
              loading={loading}
              canUndo={canUndo}
              canRedo={canRedo}
              undoReason={undoReason}
              undoStep={undoStep}
              redoReason={redoReason}
              undoHint={undoHint}
              onUndo={onUndo}
              onRedo={onRedo}
              onHistory={onHistory}
              narrowRedo
            />
          ) : null}
          {rightGivesWay ? (
            <div className="sys-header-short">
              <StageMenu
                {...(compact && stagesInMenu ? stages : undefined)}
                extras={extras}
              />
              {toolsSlot}
            </div>
          ) : null}
        </div>
        {stages ? (
          <div className="sys-header-stages">
            <StageBar {...stages} />
          </div>
        ) : null}
        {keepsFollowPill ? (
          <div className="sys-header-follow">{followPillSlot}</div>
        ) : null}
        {rightFolded ? null : (
          <div className="sys-header-right">
            <>
              {peopleSlot ? (
                <div className="sys-header-people-slot">{peopleSlot}</div>
              ) : shown.length > 0 ? (
                <ul className="sys-header-people" aria-label="People here">
                  {shown.map((person) => (
                    <li key={person.name}>
                      <Avatar
                        name={person.name}
                        colorIndex={person.colorIndex}
                        size="sm"
                      />
                    </li>
                  ))}
                  {extra > 0 ? (
                    <li className="sys-header-more">
                      <span aria-hidden="true">+{extra}</span>
                      <span className="sr-only">{extra} more</span>
                    </li>
                  ) : null}
                  {people.length > 1 ? (
                    <li className="sys-header-phone-count">
                      <span aria-hidden="true">+{people.length - 1}</span>
                      <span className="sr-only">{people.length - 1} more</span>
                    </li>
                  ) : null}
                </ul>
              ) : null}
              {canInvite ? (
                <VerbButton verb="invite" onClick={onInvite} />
              ) : null}
              {guest && appearance ? (
                <GuestAppearanceMenu
                  appearance={appearance}
                  pointers={pointers}
                />
              ) : null}
              <VerbButton verb="palette" onClick={onPalette} />
            </>
          </div>
        )}
      </div>
    </header>
  );
}
