import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { AppMenuItems, type AppMenuRow } from "../../system/AppMenuItems";
import { Card } from "../../system/Card";
import { DropOverlay } from "../../system/DropOverlay";
import {
  type ProjectCardActions,
  type ProjectCardData,
  ProjectCardList,
} from "../../system/ProjectCard";
import { Skeleton } from "../../system/Skeleton";
import { StartTile } from "../../system/StartTile";
import { SystemIcon } from "../../system/SystemIcon";
import {
  BrandLockup,
  Button,
  InlineError,
  Menu,
  useResizeObserver,
} from "../../ui";
import { revealHomeAction } from "./homeActionFocus";
import { waitingForSetupLine } from "./homeModel";
import { OpenOther, type OpenOtherProps } from "./OpenOther";
import { SetupCard, type SetupCardProps } from "./SetupCard";
import { focusSetupAction } from "./setupFocus";

/** What the Setup card needs from the caller: state and numbers, no callbacks. */
export type SetupData = Pick<
  SetupCardProps,
  | "state"
  | "progress"
  | "detail"
  | "sizeLabel"
  | "onPhone"
  | "desktop"
  | "versionProblem"
>;

export type HomeViewProps = {
  /** `loading` shows the skeleton (the 300 ms rule is the caller's); `error` is a failed read with Try again. */
  phase: "loading" | "error" | "empty" | "ready";
  projects: readonly ProjectCardData[];
  /** Null when nothing is needed. */
  setup: SetupData | null;
  /** Set while the card is dismissed and episodes wait for it: one line above Recent that brings the card back. */
  setupLine?: { count: number } | null;
  showInstallHint: boolean;
  dropActive: boolean;
  /** Real focus on the first card at load; stories leave it off. */
  autoFocusPrimary?: boolean;
  /** Freezes the skeleton at a time (stories). */
  loadingElapsedMs?: number;
  /** Files being dragged over Home; worded in the Import tile's drop line. */
  dropCount?: number;
  /** The skeleton's Retry once loading runs long, and Try again after a failed read. */
  onRetryLoad?: () => void;
  onOpenProject: (id: string, stage: ProjectCardData["stage"]) => void;
  /** Absent on a device with no folder picker: a moved episode then offers only Remove from list. */
  onFindProject?: (id: string) => void;
  /** The card menu: Reveal in folder, Duplicate, Remove from list (also the phone swipe on a healthy row and the visible button on a moved card). */
  onRevealProject: (id: string) => void;
  onDuplicateProject: (id: string) => void;
  onRemoveProject: ProjectCardActions["onRemove"];
  onImport: () => void;
  onRecord: () => void;
  onOpenOther: () => void;
  onGetReady: () => void;
  onChooseModels: () => void;
  onCancelSetup: () => void;
  onRetrySetup: () => void;
  onDismissSetup: () => void;
  onReopenSetup: () => void;
  onDismissHint: () => void;
  /** The app menu rows. */
  onSettings: () => void;
  onConnectAgent: () => void;
  onHelp: () => void;
  /** False on a device with no folder picker (a phone): Home draws no Open other. */
  canOpenOther?: boolean;
  /** The path form of Open other, for a browser with no OS folder picker. Default: the picker. */
  openOther?: Omit<OpenOtherProps, "onChooseFolder">;
  /** A refusal in plain words with its fix, under the Recent heading. */
  notice?: string;
  /** A quiet progress line while Home works ("Importing 2 files…"). */
  working?: string;
  /** Cancel callback while `working` is in a cancellable phase (e.g. staging an import). */
  onCancelWorking?: () => void;
  /** The card being opened while `working` shows. */
  busyId?: string;
  /** Spoken politely after a card is removed ("Removed from list: Name."); a new `seq` re-announces the same text. Names only, never a path. */
  removedAnnouncement?: { text: string; seq: number };
  library?: (layout: "table" | "list") => ReactNode;
  /** Whether Home is on its row layout, so the palette can say what a swipe does. */
  onNarrowChange?: (narrow: boolean) => void;
};

type SetupFocus = "reopen" | "dismiss" | "lost";

/** The picker form: the path fallback needs wiring, so Home shows the picker. */
const NO_OPEN_OTHER: Omit<OpenOtherProps, "onChooseFolder"> = {
  mode: "picker",
  path: "",
  onPathChange: () => {},
  onSubmit: () => {},
};

/** Below this container width Home is the phone layout (40rem at 16 px). */
const PHONE_MAX_PX = 640;

/** True while the host is narrower than the phone breakpoint. */
function useNarrow(host: RefObject<HTMLElement | null>): boolean {
  const [narrow, setNarrow] = useState(false);
  const measure = useCallback(() => {
    const el = host.current;
    if (!el) return;
    const width = el.getBoundingClientRect().width;
    setNarrow(width > 0 && width < PHONE_MAX_PX);
  }, [host]);
  useLayoutEffect(measure, [measure]);
  useResizeObserver(host, measure);
  return narrow;
}

function ShareGlyph() {
  return (
    <svg
      className="sys-home-share"
      viewBox="0 0 24 24"
      width="20"
      height="20"
      aria-hidden="true"
      focusable="false"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M12 15V3" />
      <path d="m8 7 4-4 4 4" />
      <path d="M8 11H7a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6a2 2 0 0 0-2-2h-1" />
    </svg>
  );
}

/** Home's app menu: the wordmark opens Settings, Connect agent and Help, as the Project menu does in a project. */
function HomeHeader({
  onSettings,
  onConnectAgent,
  onHelp,
}: Pick<HomeViewProps, "onSettings" | "onConnectAgent" | "onHelp">) {
  const [open, setOpen] = useState(false);
  const rows: Record<AppMenuRow, () => void> = {
    settings: onSettings,
    agent: onConnectAgent,
    help: onHelp,
  };
  return (
    <header className="sys-home-header">
      <h1 className="sr-only">ShareCut</h1>
      <Menu
        open={open}
        onOpenChange={setOpen}
        label="App menu"
        className="ui-menu-root sys-menu sys-header-menu"
        trigger={(props) => (
          <button
            type="button"
            className="sys-home-menu"
            aria-label="ShareCut app menu"
            data-app-menu
            {...props}
          >
            <BrandLockup name="ShareCut" className="sys-home-lockup" />
            <SystemIcon name="chevron-down" size={16} />
          </button>
        )}
      >
        <AppMenuItems
          onSelect={(row) => {
            setOpen(false);
            rows[row]();
          }}
        />
      </Menu>
    </header>
  );
}

/**
 * Home: two Source tiles over the recent episodes, with the Setup card and the
 * Add to Home Screen hint when they apply. Presentational: data in, callbacks
 * out.
 */
export function HomeView({
  phase,
  projects,
  setup,
  setupLine = null,
  showInstallHint,
  dropActive,
  autoFocusPrimary = false,
  loadingElapsedMs,
  dropCount,
  onRetryLoad,
  onOpenProject,
  onFindProject,
  onRevealProject,
  onDuplicateProject,
  onRemoveProject,
  onImport,
  onRecord,
  onOpenOther,
  onGetReady,
  onChooseModels,
  onCancelSetup,
  onRetrySetup,
  onDismissSetup,
  onReopenSetup,
  onDismissHint,
  onSettings,
  onConnectAgent,
  onHelp,
  canOpenOther = true,
  openOther = NO_OPEN_OTHER,
  notice,
  working,
  onCancelWorking,
  busyId,
  removedAnnouncement,
  library,
  onNarrowChange,
}: HomeViewProps) {
  const host = useRef<HTMLDivElement>(null);
  const narrow = useNarrow(host);
  useEffect(() => {
    onNarrowChange?.(narrow);
  }, [narrow, onNarrowChange]);
  const empty = phase === "empty";
  const [slowLoad, setSlowLoad] = useState(false);
  const showBar = narrow && !empty && (phase !== "loading" || slowLoad);
  const [answered, setAnswered] = useState(phase !== "loading");
  if (phase !== "loading" && !answered) setAnswered(true);
  const held = !narrow && phase === "loading" && !slowLoad && !answered;
  const setupHeld =
    held && (setup?.state === "checking" || setup?.state === "needed");
  const movedTileFocus = useRef<string | null>(null);
  const startTiles = useCallback((node: HTMLDivElement | null) => {
    if (!node) return;
    return () => {
      const focused = node.ownerDocument.activeElement;
      if (focused && node.contains(focused)) {
        movedTileFocus.current = focused.matches(".sys-start--import")
          ? ".sys-start--import"
          : ".sys-start--record";
      }
    };
  }, []);
  useLayoutEffect(() => {
    const selector = movedTileFocus.current;
    movedTileFocus.current = null;
    const root = host.current;
    if (
      selector &&
      root &&
      root.ownerDocument.activeElement === root.ownerDocument.body
    ) {
      root
        .querySelector<HTMLButtonElement>(selector)
        ?.focus({ preventScroll: true });
    }
  }, [empty, narrow, showBar, held]);
  const setupFocus = useRef<SetupFocus | null>(null);
  const lastRemoval = useRef(false);
  const lineButton = useRef<HTMLButtonElement | null>(null);
  const lineId = useId();
  const lineRef = useCallback((node: HTMLButtonElement | null) => {
    if (!node) return;
    lineButton.current = node;
    return () => {
      lineButton.current = null;
      if (
        node.ownerDocument.activeElement === node &&
        setupFocus.current === null
      ) {
        setupFocus.current = "lost";
      }
    };
  }, []);
  const lineCount = setupLine?.count ?? null;
  const hasSetup = setup !== null;
  useLayoutEffect(() => {
    const kind = setupFocus.current;
    setupFocus.current = null;
    const root = host.current;
    if (!kind || !root) return;
    const doc = root.ownerDocument;
    if (doc.activeElement !== doc.body) return;
    if (kind === "dismiss") {
      if (lineButton.current) {
        lineButton.current.focus({ preventScroll: true });
        return;
      }
    } else {
      const card = root.querySelector<HTMLElement>(".sys-setup");
      if (card && focusSetupAction(card, true, true)) {
        if (kind === "reopen" && doc.activeElement instanceof HTMLElement) {
          revealHomeAction(root, doc.activeElement);
        }
        return;
      }
    }
    root
      .querySelector<HTMLElement>(
        phase === "empty"
          ? ".sys-start--import"
          : '[data-project-open]:not([aria-disabled="true"])',
      )
      ?.focus({ preventScroll: true });
  }, [lineCount, hasSetup, phase]);
  useEffect(() => {
    if (phase !== "loading") setSlowLoad(false);
  }, [phase]);
  useEffect(() => {
    if (!lastRemoval.current) return;
    lastRemoval.current = false;
    const root = host.current;
    if (phase !== "empty" || !root) return;
    if (root.ownerDocument.activeElement !== root.ownerDocument.body) return;
    const tile = root.querySelector<HTMLButtonElement>(".sys-start--import");
    if (!tile) return;
    tile.focus({ preventScroll: true });
    revealHomeAction(root, tile);
  }, [phase, projects]);
  useEffect(() => {
    if (!autoFocusPrimary || (phase !== "ready" && phase !== "empty")) return;
    const root = host.current;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    root
      ?.querySelector<HTMLButtonElement>(
        phase === "empty"
          ? ".sys-start--import"
          : '[data-project-open]:not([aria-disabled="true"])',
      )
      ?.focus({ preventScroll: true });
  }, [autoFocusPrimary, phase]);
  const tileSize = narrow ? "phone-bar" : empty ? 220 : 160;
  const tiles = (
    <>
      <StartTile
        kind="import"
        size={tileSize}
        state={dropActive ? "drag-hover" : "rest"}
        variant={empty ? "primary" : "default"}
        dragCount={dropCount}
        onActivate={onImport}
      />
      <StartTile kind="record" size={tileSize} onActivate={onRecord} />
    </>
  );

  let recent: ReactNode;
  if (phase === "loading") {
    recent = (
      <Skeleton
        layout={narrow ? "list" : "cards"}
        rows={narrow ? 4 : 6}
        elapsedMs={loadingElapsedMs}
        onRetry={onRetryLoad}
        onSlow={() => setSlowLoad(true)}
      />
    );
  } else if (phase === "error") {
    recent = (
      <div className="sys-home-load-error" role="alert">
        <p className="sys-home-empty">Couldn&apos;t load your episodes.</p>
        {onRetryLoad ? <Button onClick={onRetryLoad}>Try again</Button> : null}
      </div>
    );
  } else if (empty) {
    recent = <p className="sys-home-empty">Your episodes will appear here.</p>;
  } else {
    recent = (
      <ProjectCardList
        projects={projects}
        variant={narrow ? "row" : "card"}
        label="Recent episodes"
        busyId={busyId}
        onOpen={onOpenProject}
        onFind={onFindProject}
        actions={{
          onReveal: onRevealProject,
          onDuplicate: onDuplicateProject,
          onRemove: (id) => {
            lastRemoval.current =
              projects.length === 1 && projects[0]?.id === id;
            return onRemoveProject(id);
          },
        }}
      />
    );
  }

  return (
    <div
      ref={host}
      className="sys-home"
      data-daw-app-chrome
      data-narrow={narrow || undefined}
      data-phase={phase}
    >
      <div className="sys-home-column">
        <HomeHeader
          onSettings={onSettings}
          onConnectAgent={onConnectAgent}
          onHelp={onHelp}
        />
        <main className="sys-home-main">
          {narrow && !empty ? null : (
            <div
              ref={startTiles}
              className={
                narrow ? "sys-home-tiles sys-start-pair" : "sys-home-tiles"
              }
              data-held={held || undefined}
              inert={held}
            >
              {tiles}
            </div>
          )}
          {narrow && empty ? (
            <p className="sys-home-drop">Drop a file anywhere to start.</p>
          ) : null}
          {setup ? (
            <div
              className="sys-home-hold sys-home-hold--setup"
              data-held={setupHeld || undefined}
            >
              <SetupCard
                {...setup}
                onGetReady={onGetReady}
                onChoose={onChooseModels}
                onCancel={onCancelSetup}
                onRetry={onRetrySetup}
                onNotNow={() => {
                  setupFocus.current = "dismiss";
                  onDismissSetup();
                }}
              />
            </div>
          ) : null}
          {setupLine ? (
            <div className="sys-setup-next">
              <p id={lineId} className="sys-setup-next-text">
                {waitingForSetupLine(setupLine.count)}
              </p>
              <button
                ref={lineRef}
                type="button"
                className="sys-text-btn"
                aria-describedby={lineId}
                onClick={() => {
                  setupFocus.current = "reopen";
                  onReopenSetup();
                }}
              >
                Show setup
              </button>
            </div>
          ) : null}
          <section className="sys-home-recent" aria-labelledby="home-recent">
            <div className="sys-home-recent-head" data-held={held || undefined}>
              <h2 id="home-recent" className="sys-home-recent-title">
                Recent
              </h2>
              {working ? (
                <p className="sys-home-working" role="status">
                  {working}
                </p>
              ) : null}
              {working && onCancelWorking ? (
                <button
                  type="button"
                  className="sys-text-btn sys-home-working-cancel"
                  onClick={onCancelWorking}
                >
                  Cancel
                </button>
              ) : null}
              {canOpenOther ? (
                <OpenOther {...openOther} onChooseFolder={onOpenOther} />
              ) : null}
            </div>
            <InlineError message={notice} />
            {showInstallHint ? (
              <div
                className="sys-home-hold"
                data-held={held || undefined}
                inert={held}
              >
                <Card
                  tone="hint"
                  title={
                    <span className="sys-home-hint">
                      For full screen, tap{" "}
                      <span className="sys-home-nowrap">
                        <ShareGlyph /> Share,
                      </span>{" "}
                      then Add to Home Screen.
                    </span>
                  }
                  dismissLabel="Dismiss: Add to Home Screen hint"
                  onDismiss={onDismissHint}
                >
                  {null}
                </Card>
              </div>
            ) : null}
            {recent}
          </section>
          {library ? library(narrow ? "list" : "table") : null}
        </main>
      </div>
      {showBar ? (
        <div ref={startTiles} className="sys-home-bar sys-start-pair">
          {tiles}
        </div>
      ) : null}
      {dropActive ? <DropOverlay label="Drop to start an episode" /> : null}
      <p className="sr-only" role="status">
        {dropActive ? "Drop to start an episode" : ""}
      </p>
      <p className="sr-only" role="status">
        <span key={removedAnnouncement?.seq ?? 0}>
          {removedAnnouncement?.text ?? ""}
        </span>
      </p>
    </div>
  );
}
