import { memo, type ReactNode, useRef } from "react";
import { useShallow } from "zustand/react/shallow";
import { twoFingerUndoAvailable } from "../../commands/gestures";
import { useShortViewport } from "../../hooks/useShortViewport";
import { useTimelineFocusRegion } from "../../hooks/useTimelineFocusRegion";
import { useTwoFingerTap } from "../../hooks/useTwoFingerTap";
import { PresenceGhostLayer } from "../../presence/PresenceGhostLayer";
import { usePresenceCursorSource } from "../../presence/usePresenceCursorSource";
import { RosterJoinAnnouncements } from "../../presence/useRosterJoinAnnouncements";
import { useDawStore } from "../../state/dawStore";
import { stageRoleOf } from "../../state/stageRoutes";
import { AppHeader } from "../../system/AppHeader";
import { StageBar } from "../../system/StageBar";
import { useUndoCoachTip } from "../../system/useCoachTip";
import { stageLabel } from "../../system/verbs";
import type { StageSheet } from "../../types/stage";
import { roleCan } from "../../utils/can";
import {
  CompactTrackActions,
  useCompactTrackActions,
} from "../edit/compactTrackActions";
import { ToolsButton } from "../edit/ToolsButton";
import {
  AVAILABLE_VIEW_ANCHOR,
  type ViewAnchorAvailability,
} from "../edit/useViewAnchor";
import { AvatarStack } from "./AvatarStack";
import { BannerStack } from "./BannerStack";
import { FrameAlertProvider } from "./FrameAlerts";
import { PlayerBar } from "./PlayerBar";
import { playerPlacementOf } from "./playerPlacement";
import { SheetHost } from "./SheetHost";
import { STAGE_BODY_ID, StageFrameView } from "./StageFrameView";
import { StatusLive } from "./StatusLive";
import { useAnnounceStageSwitch } from "./useAnnounceStageSwitch";
import { useFrameHeaderBoundary } from "./useFrameHeaderBoundary";
import { useHeaderProps } from "./useHeaderProps";
import {
  usePlayerPlacementAttribute,
  useShellAttributes,
} from "./useShellAttributes";
import { useShortFrame } from "./useShortFrame";

export type StageFrameProps = {
  guestShare?: boolean;
  /** Content for the View and Mix sheets; History is hosted by the frame. */
  sheets?: Partial<Record<StageSheet, ReactNode>>;
  /** The stage host for the open stage. */
  children: (viewAnchor: ViewAnchorAvailability) => ReactNode;
};

function StageFrameAdapter({
  guestShare = false,
  sheets,
  children,
}: StageFrameProps) {
  const shell = useShellAttributes();
  const handheld = useDawStore((s) => s.handheldLandscape);
  const shortViewport = useShortViewport();
  const { stage, role, setTimelineFocused, hasAudio, hasTracks } = useDawStore(
    useShallow((s) => ({
      stage: s.stage,
      role: stageRoleOf(s.guestMode),
      setTimelineFocused: s.setTimelineFocused,
      hasAudio:
        s.project === null ||
        s.project.tracks.length > 0 ||
        s.isPlaying ||
        s.sourcePreview !== null,
      hasTracks: s.project === null || s.project.tracks.length > 0,
    })),
  );
  const placement = playerPlacementOf({
    stage,
    shell,
    role,
    short: shortViewport,
    handheld,
    hasAudio,
  });
  usePlayerPlacementAttribute(placement);
  useAnnounceStageSwitch(stage);
  const headerProps = useHeaderProps();
  const rootRef = useRef<HTMLDivElement>(null);
  usePresenceCursorSource(rootRef);
  const shortFrame = useShortFrame(rootRef);
  useFrameHeaderBoundary(rootRef, shell);
  const toolsRef = useRef<HTMLButtonElement | null>(null);
  const trackActionsInTools = useCompactTrackActions(
    rootRef,
    shortFrame,
    shell,
    toolsRef,
  );
  const twoFingerUndo = useDawStore((s) => twoFingerUndoAvailable(shell, s));
  useTwoFingerTap(rootRef, { enabled: twoFingerUndo });
  // A link shows one coach tip at a time.
  const roleHint = headerProps.guest?.hint;
  const undoTip = useUndoCoachTip(
    twoFingerUndo && !roleHint?.shown,
    roleHint?.deferAutomatic,
  );
  const undoHint = {
    text: undoTip.text,
    shown: undoTip.shown,
    onDismiss: undoTip.dismiss,
  };
  const playerHistory =
    placement === "bar" &&
    shell === "phone" &&
    headerProps.guest?.role !== undefined &&
    roleCan(headerProps.guest.role, "edit")
      ? {
          loading: headerProps.loading,
          canUndo: headerProps.canUndo,
          canRedo: headerProps.canRedo,
          undoReason: headerProps.undoReason,
          undoStep: headerProps.undoStep,
          redoReason: headerProps.redoReason,
          onUndo: headerProps.onUndo,
          onRedo: headerProps.onRedo,
          onHistory: headerProps.onHistory,
          undoHint,
        }
      : undefined;

  // Header and Player keep transport keys working after a click (true). Edit
  // sets its own regions inside the body; every other stage's body is not the
  // timeline.
  const headerRegion = useTimelineFocusRegion<HTMLDivElement>(
    true,
    setTimelineFocused,
  );
  const playerRegion = useTimelineFocusRegion<HTMLDivElement>(
    true,
    setTimelineFocused,
  );
  const bodyRegion = useTimelineFocusRegion<HTMLElement>(
    false,
    setTimelineFocused,
  );

  const view = (
    <FrameAlertProvider>
      <StageFrameView
        shell={shell}
        stage={stage}
        stageLabel={stageLabel(stage)}
        guest={guestShare}
        header={
          <AppHeader
            {...headerProps}
            stage={stage}
            undoHint={undoHint}
            historyInPlayer={Boolean(playerHistory)}
            stages={
              headerProps.stages && {
                ...headerProps.stages,
                panelId: STAGE_BODY_ID,
              }
            }
            peopleSlot={<AvatarStack variant="header" />}
            menuPeople={<AvatarStack variant="menu" />}
            followPillSlot={<AvatarStack variant="pill" />}
            compact={shortFrame}
            stagesInMenu={shell === "phone" || shortFrame}
            toolsSlot={
              shortFrame && stage === "edit" && hasTracks ? (
                <ToolsButton ref={toolsRef} />
              ) : null
            }
          />
        }
        banners={<BannerStack guestShare={guestShare} />}
        player={
          placement === "bar" || placement === "dock" ? (
            <PlayerBar placement={placement} history={playerHistory} />
          ) : null
        }
        tabs={
          shell === "phone" && headerProps.stages ? (
            <StageBar
              {...headerProps.stages}
              form="tabs"
              panelId={STAGE_BODY_ID}
            />
          ) : null
        }
        sheet={<SheetHost content={sheets} folded={shortFrame} />}
        live={
          <>
            <StatusLive />
            <RosterJoinAnnouncements />
          </>
        }
        overlay={<PresenceGhostLayer rootRef={rootRef} />}
        bindings={{
          root: rootRef,
          header: headerRegion,
          body: stage === "edit" ? undefined : bodyRegion,
          player: playerRegion,
        }}
      >
        {children(
          shortFrame
            ? { kind: "unavailable", returnTarget: () => toolsRef.current }
            : AVAILABLE_VIEW_ANCHOR,
        )}
      </StageFrameView>
    </FrameAlertProvider>
  );
  return (
    <CompactTrackActions.Provider value={trackActionsInTools}>
      {view}
    </CompactTrackActions.Provider>
  );
}

/**
 * The app-wired frame: header, banners, the stage body slot, the Player and
 * the phone tab bar. The stage hosts slot in as children. Engines and dialogs
 * stay in `DawApp`, outside the frame, so a live take, the playhead and the
 * selection survive a stage switch.
 */
export const StageFrame = memo(StageFrameAdapter);
