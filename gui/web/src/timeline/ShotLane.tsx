import {
  type CSSProperties,
  type MouseEvent,
  memo,
  type RefObject,
  useMemo,
  useState,
} from "react";
import { buildCommandContext, evaluateWhen } from "../commands/context";
import { runPointerCommand } from "../commands/pointer";
import { reviewShot } from "../commands/videoReview";
import {
  matchesMedia,
  mediaQuerySubscription,
  useMediaQueryStore,
} from "../hooks/useMediaQueryStore";
import { useShotLanePictures } from "../hooks/useShotLanePictures";
import { usePlayheadShotId } from "../hooks/useVideoProgram";
import { SPACE_PLAYS } from "../keymap/typing";
import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import { useCoachTip } from "../system/useCoachTip";
import type { ProgramShotView, ProgramView } from "../types/project.generated";
import { COARSE_POINTER_MQ } from "../utils/handheldScreen";
import { clientXToTimelineSec } from "../utils/timelinePointer";
import { cameraNameOf, shotName } from "../video/programBarCopy";
import {
  type LaneShot,
  layoutShotLane,
  MIN_SHOT_PX,
  MIN_TOUCH_SHOT_PX,
  pictureHoles,
  sheetSizePx,
  shotBlocks,
  shotThumbs,
} from "../video/shotLane";
import { laneColor } from "./laneColors";
import { seekOnTimeline, selectOnTimeline } from "./selectOnTimeline";
import { TimelineCoachHint } from "./TrimHint";
import { useLaneViewportWindow } from "./useLaneViewportWindow";

/** Narrower than this, a name is only its first letter. */
const MIN_LABEL_PX = 40;

const subscribeTouch = mediaQuerySubscription([COARSE_POINTER_MQ]);
const readTouch = () => matchesMedia(COARSE_POINTER_MQ);

/** While switches are reviewed, a press moves the review: the keys act on its shot. */
function selectShot(shot: ProgramShotView): void {
  const { playheadSec, programSession, patchProgramSession } =
    useDawStore.getState();
  if (programSession?.reviewShotId == null) {
    patchProgramSession({ timelineShotId: shot.id });
    selectOnTimeline({ kind: "shot", id: shot.id });
  } else reviewShot(shot.id, { shownOn: ["timeline"] });
  const inside = shot.start <= playheadSec && playheadSec < shot.end;
  if (!inside) seekOnTimeline(shot.start);
}

/**
 * The second press of a double-click inspects what the first one selected. That
 * one may have moved the show, and another shot, under the finger.
 */
function pressShot(
  event: MouseEvent<HTMLButtonElement>,
  shot: ProgramShotView,
): void {
  const { programSession } = useDawStore.getState();
  // Enter marks the shot reviewed, so the focus of a click must not take it.
  if (event.detail > 0 && programSession?.reviewShotId != null) {
    event.currentTarget.blur();
  }
  if (event.detail < 2) selectShot(shot);
  else if (event.detail === 2)
    runPointerCommand("edit.inspect", { open: true });
}

/** What a pressed shot is for, said once under the first one: its keys, or the double-tap. */
function useShotTip() {
  const keys = useCoachTip("shotKeys");
  const tap = useCoachTip("shotTap");
  const [at, setAt] = useState<{
    readonly anchor: RefObject<Element>;
    readonly point: { readonly x: number; readonly y: number };
  } | null>(null);
  const tip = keys.shown ? keys : tap;
  return {
    teach: ({ currentTarget, clientX }: MouseEvent) => {
      const { left, height } = currentTarget.getBoundingClientRect();
      setAt({
        anchor: { current: currentTarget },
        point: { x: clientX - left, y: height },
      });
      if (evaluateWhen("programKeysActive", buildCommandContext()).ok) {
        keys.show();
      }
      tap.show();
    },
    hint:
      tip.shown && at ? (
        <TimelineCoachHint
          {...at}
          hint={{
            text: tip.text,
            shown: true,
            onDismiss: tip.dismiss,
            onRelease: tip.release,
          }}
        />
      ) : null,
  };
}

type ShotLaneProps = {
  readonly heightPx: number;
  readonly width: number;
  readonly pxPerSec: number;
  readonly endSec: number;
};

function ShotLaneRow({
  projectPath,
  program,
  heightPx,
  width,
  pxPerSec,
  endSec,
}: ShotLaneProps & {
  readonly projectPath: string;
  readonly program: ProgramView;
}) {
  const { timelines, picture, sheetUrlOf } = useShotLanePictures(projectPath);
  const selectedId = useDawStore((s) =>
    s.selection?.kind === "shot" ? s.selection.id : null,
  );
  const tracks = useDaw((s) => s.project?.tracks);
  const window = useLaneViewportWindow(true, width);
  const viewPx = useDawStore((s) => s.timelineViewportWidth);
  const fromPx = window?.leftPx ?? 0;
  const toPx = window?.rightPx ?? width;

  const blocks = useMemo(() => shotBlocks(program, endSec), [program, endSec]);
  const touch = useMediaQueryStore(subscribeTouch, readTouch, () => false);
  const minPx = touch ? MIN_TOUCH_SHOT_PX : MIN_SHOT_PX;
  const { shots, stretches } = useMemo(
    () =>
      layoutShotLane({
        blocks,
        pxPerSec,
        fromPx,
        toPx,
        minPx,
        keepId: selectedId,
      }),
    [blocks, pxPerSec, fromPx, toPx, minPx, selectedId],
  );
  // One Tab stop, on the shot at the playhead: the playhead's keys reach the others.
  const playheadShotId = usePlayheadShotId();
  const inView = shots.filter(
    ({ shot, leftPx, widthPx }) =>
      shot && leftPx + widthPx >= fromPx && leftPx <= toPx,
  );
  const tabStopId = (
    inView.find(({ shot }) => shot?.id === playheadShotId) ?? inView[0]
  )?.shot?.id;
  const thumbs = useMemo(
    () =>
      shotThumbs({
        shots,
        pxPerSec,
        fromPx,
        toPx,
        viewPx,
        heightPx,
        timelines,
        picture,
        sheetUrlOf,
      }),
    [
      shots,
      pxPerSec,
      fromPx,
      toPx,
      viewPx,
      heightPx,
      timelines,
      picture,
      sheetUrlOf,
    ],
  );
  const holes = useMemo(() => pictureHoles(picture), [picture]);
  const colorOf = useMemo(() => {
    const colors = new Map(
      (tracks ?? []).map((track, index) => [
        track.id,
        laneColor(track.role, index),
      ]),
    );
    return new Map(
      program.cameras.map((camera) => [
        camera.id,
        colors.get(camera.follows_track_id),
      ]),
    );
  }, [program.cameras, tracks]);

  const [sheetWidthPx, sheetHeightPx] = sheetSizePx(heightPx);
  const { teach, hint } = useShotTip();
  const reviewing = useDawStore((s) => s.programSession?.reviewShotId != null);
  const styleOf = ({ leftPx, widthPx, cam }: LaneShot) =>
    ({
      left: leftPx,
      width: widthPx,
      "--shot-color": (cam && colorOf.get(cam)) || undefined,
    }) as CSSProperties;

  return (
    <div
      className="shot-lane"
      style={{ width }}
      role="group"
      aria-label="Camera shots"
    >
      {/* Position-based seek underlay, as .lane-seek; the ruler has the keyboard scrub. */}
      <div
        className="shot-lane-seek"
        role="presentation"
        onClick={(event) => {
          const { scrollLeft, selection, programSession } =
            useDawStore.getState();
          // The first press of a double-tap can move its shot from under the finger.
          if (
            event.detail === 2 &&
            selection?.kind === "shot" &&
            selection.id === programSession?.timelineShotId
          ) {
            runPointerCommand("edit.inspect", { open: true });
            return;
          }
          const { clientX, currentTarget } = event;
          seekOnTimeline(
            clientXToTimelineSec(
              clientX,
              currentTarget,
              scrollLeft,
              pxPerSec,
              endSec,
            ),
          );
          selectOnTimeline(null);
        }}
      />
      <div className="shot-lane-pictures" aria-hidden="true">
        {thumbs.map(({ leftPx, widthPx, sheetUrl, sheetXPx, sheetYPx }) => (
          <div
            key={leftPx}
            className="shot-lane-thumb"
            style={{
              left: leftPx,
              width: widthPx,
              backgroundImage: `url("${sheetUrl}")`,
              backgroundSize: `${sheetWidthPx}px ${sheetHeightPx}px`,
              backgroundPosition: `${sheetXPx}px ${sheetYPx}px`,
            }}
          />
        ))}
        {stretches.map(({ leftPx, widthPx }) => (
          <div
            key={leftPx}
            className="shot-lane-stretch"
            style={{ left: leftPx, width: widthPx }}
          />
        ))}
        {holes.map(({ start, end }) => (
          <div
            key={start}
            className="shot-lane-hole"
            style={{ left: start * pxPerSec, width: (end - start) * pxPerSec }}
          />
        ))}
      </div>
      {shots.map((item) => {
        const { shot, cam, start, widthPx } = item;
        const label =
          widthPx >= MIN_LABEL_PX ? (
            <span className="shot-lane-label">
              {shot?.locked_by === "pin" ? (
                <SystemIcon name="pin" size={12} />
              ) : null}
              <span>{cameraNameOf(program, cam)}</span>
              {shot && shot.also.length > 0 ? (
                <span>+{shot.also.length}</span>
              ) : null}
            </span>
          ) : null;
        if (!shot) {
          return (
            <div
              key={`free-${String(start)}`}
              className="shot-lane-shot"
              data-free="true"
              style={styleOf(item)}
            >
              {label}
            </div>
          );
        }
        const name = shotName(program, shot);
        return (
          <button
            key={shot.id}
            type="button"
            className="shot-lane-shot"
            data-shot-id={shot.id}
            style={styleOf(item)}
            aria-label={name}
            aria-pressed={shot.id === selectedId}
            tabIndex={shot.id === tabStopId ? 0 : -1}
            title={name}
            {...SPACE_PLAYS}
            onClick={(event) => {
              pressShot(event, shot);
              // A review shows the keys of its shot by itself.
              if (event.detail === 1 && !reviewing) teach(event);
            }}
          >
            {label}
          </button>
        );
      })}
      {hint}
    </div>
  );
}

/**
 * The show's camera shots under the ruler in Edit, each with its pictures. A
 * press selects a shot, and the angle keys and the Inspector then act on it.
 */
export const ShotLane = memo(function ShotLane(props: ShotLaneProps) {
  const projectPath = useHostVideoProjectPath();
  const program = useDaw((s) => s.project?.video);
  return projectPath !== null && program && props.heightPx > 0 ? (
    <ShotLaneRow
      key={projectPath}
      projectPath={projectPath}
      program={program}
      {...props}
    />
  ) : null;
});
