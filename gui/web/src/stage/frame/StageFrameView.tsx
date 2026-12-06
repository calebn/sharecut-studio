import {
  type MouseEvent,
  type ReactNode,
  type Ref,
  useCallback,
  useRef,
} from "react";
import type { ShellBreakpoint } from "../../state/types";
import type { StageId } from "../../types/stage";

export const STAGE_BODY_ID = "stage-body";
export const STAGE_PLAYER_ID = "stage-player";

export type StageFrameViewProps = {
  shell: ShellBreakpoint;
  stage: StageId;
  /** Accessible name of the stage body. */
  stageLabel: string;
  guest?: boolean;
  header: ReactNode;
  banners?: ReactNode;
  /** The stage host. */
  children: ReactNode;
  /** The Player bar; null on Record. */
  player?: ReactNode;
  /** The phone tab bar; null off phone and for a link with one stage. */
  tabs?: ReactNode;
  sheet?: ReactNode;
  live?: ReactNode;
  overlay?: ReactNode;
  bindings?: {
    root?: Ref<HTMLDivElement>;
    header?: Ref<HTMLDivElement>;
    body?: Ref<HTMLElement>;
    player?: Ref<HTMLDivElement>;
  };
};

/**
 * Lays the frame out top to bottom: header, banners, the stage body,
 * the Player, and on a phone the tab bar. Props only; the adapter owns the
 * store, the role and the focus regions.
 */
export function StageFrameView({
  shell,
  stage,
  stageLabel,
  guest = false,
  header,
  banners,
  children,
  player,
  tabs,
  sheet,
  live,
  overlay,
  bindings,
}: StageFrameViewProps) {
  const playerElRef = useRef<HTMLDivElement | null>(null);
  const playerBindingRef = bindings?.player;
  const setPlayerRef = useCallback(
    (node: HTMLDivElement | null) => {
      playerElRef.current = node;
      if (typeof playerBindingRef === "function") {
        const cleanup = playerBindingRef(node);
        if (typeof cleanup === "function") {
          return () => {
            playerElRef.current = null;
            cleanup();
          };
        }
        return undefined;
      }
      if (playerBindingRef) {
        playerBindingRef.current = node;
      }
      return undefined;
    },
    [playerBindingRef],
  );
  const handleSkipToPlayer = useCallback(
    (event: MouseEvent<HTMLAnchorElement>) => {
      event.preventDefault();
      playerElRef.current?.focus({ preventScroll: true });
    },
    [],
  );

  return (
    <div
      ref={bindings?.root}
      className={[
        "stage-frame",
        `stage-frame--${shell}`,
        guest ? "stage-frame--guest" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      data-stage={stage}
    >
      {player ? (
        <a
          href={`#${STAGE_PLAYER_ID}`}
          className="stage-skip-link"
          onClick={handleSkipToPlayer}
        >
          Skip to player
        </a>
      ) : null}
      <div ref={bindings?.header} className="stage-frame-header">
        {header}
      </div>
      <div className="stage-frame-banners">{banners}</div>
      <main
        ref={bindings?.body}
        id={STAGE_BODY_ID}
        className="stage-frame-body"
        aria-label={stageLabel}
        tabIndex={-1}
      >
        {children}
      </main>
      {player ? (
        <div
          ref={setPlayerRef}
          id={STAGE_PLAYER_ID}
          className="stage-frame-player"
          role="region"
          aria-label="Playback controls"
          tabIndex={-1}
        >
          {player}
        </div>
      ) : null}
      {tabs ? (
        <nav className="stage-frame-tabs" aria-label="Stages">
          {tabs}
        </nav>
      ) : null}
      {sheet}
      {live}
      {overlay}
    </div>
  );
}
