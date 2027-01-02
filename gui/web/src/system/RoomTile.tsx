import type { CSSProperties, ReactNode } from "react";
import { presenceColorVar } from "../presence/colors";
import { tip } from "../ui/tip";
import type { SystemIconName } from "./icons";
import { PersonAvatar, type PersonData } from "./Person";
import { ROOM_TILE_TEXT } from "./personStates";
import {
  cantHearMark,
  clipCount,
  effectiveLive,
  type LiveProps,
  type RoomConnection,
  type RoomSaving,
  type RoomTileProps,
  roomTileLabel,
  roomTileStatus,
  savingFraction,
} from "./roomTileModel";
import { SkeletonBlock } from "./Skeleton";
import { SystemIcon } from "./SystemIcon";

const SIGNAL: Record<RoomConnection, { icon: SystemIconName; title: string }> =
  {
    good: { icon: "signal-high", title: "Good connection" },
    weak: { icon: "signal-low", title: ROOM_TILE_TEXT.weak },
    lost: { icon: "signal-zero", title: "Connection lost" },
  };

function SavingRing({ saving }: { saving: Exclude<RoomSaving, "saving"> }) {
  const done = saving === "saved";
  const lost = saving === "not-recorded";
  const failed = saving === "failed" || lost;
  const partial = saving === "partly-saved";
  const needsFinish = saving === "needs-finish";
  const fraction =
    typeof saving === "object" ? savingFraction(saving.done, saving.total) : 1;
  const tone = lost
    ? "danger"
    : failed || partial || needsFinish
      ? "warning"
      : done
        ? "success"
        : "progress";
  return (
    <>
      <svg
        className={`sys-room-saving sys-room-saving--${tone}`}
        viewBox="0 0 100 100"
        aria-hidden="true"
      >
        <circle className="sys-room-saving-track" cx="50" cy="50" r="46" />
        {/* A zero-length arc with round caps would still draw a dot. */}
        {fraction > 0 ? (
          <circle
            className="sys-room-saving-fill"
            cx="50"
            cy="50"
            r="46"
            // pathLength makes the dash a 0..1 share; the turn starts the arc at 12 o'clock.
            pathLength={1}
            strokeDasharray={`${fraction} 1`}
            transform="rotate(-90 50 50)"
          />
        ) : null}
      </svg>
      {done ? (
        <span className="sys-room-saving-mark sys-room-saving-mark--success">
          <SystemIcon name="check" size={14} />
        </span>
      ) : null}
      {failed || partial || needsFinish ? (
        <span className={`sys-room-saving-mark sys-room-saving-mark--${tone}`}>
          !
        </span>
      ) : null}
    </>
  );
}

type TileBodyProps = {
  props: Exclude<RoomTileProps, { presence: "placeholder" }>;
  level?: number;
  speaking?: boolean;
  saving?: RoomSaving | null;
  isMe?: boolean;
  you?: boolean;
  onPress?: () => void;
  badges?: ReactNode;
  glyphs?: ReactNode;
  numeral?: 1 | 2 | 3;
};

function TileBody({
  props,
  level = 0,
  speaking,
  saving,
  isMe,
  you,
  onPress,
  badges,
  glyphs,
  numeral,
}: TileBodyProps) {
  const { person } = props;
  const presence =
    props.presence === "live" && props.connection === "lost"
      ? "lost"
      : props.presence;
  const status = roomTileStatus(props);
  const shortName = person.number
    ? person.name.slice(0, -person.number.length - 1)
    : person.name;
  const levelStyle = { "--sys-room-level": level } as CSSProperties;
  return (
    <div
      className="sys-room-tile"
      role="group"
      aria-label={roomTileLabel(props)}
      // A lost connection is a live person, so it shares the dimmed styling of the away states.
      data-presence={presence}
      data-speaking={speaking ? "" : undefined}
      style={
        {
          "--sys-person-color": presenceColorVar(person.colorIndex),
        } as CSSProperties
      }
    >
      {props.host ? (
        <span className="sys-room-host" aria-hidden="true">
          <SystemIcon name="record" size={12} />
        </span>
      ) : null}
      {you && onPress ? (
        <div className="sys-room-cues">
          <span className="sys-room-devices" aria-hidden="true">
            <SystemIcon name="sliders-horizontal" size={14} />
            {ROOM_TILE_TEXT.devices}
          </span>
          {badges}
        </div>
      ) : (
        badges
      )}
      {onPress ? (
        <button
          type="button"
          className="sys-room-press"
          aria-label={ROOM_TILE_TEXT.devices}
          onClick={onPress}
        />
      ) : null}
      <div className="sys-room-main">
        <div className="sys-room-face" style={levelStyle}>
          <PersonAvatar person={person} size={32} />
          {numeral ? (
            // Spoken once when the countdown opens; the numeral itself stays silent.
            <span className="sys-room-numeral" aria-hidden="true">
              {numeral}
            </span>
          ) : null}
          {saving && saving !== "saving" ? (
            <SavingRing saving={saving} />
          ) : null}
        </div>
        {status ? <span className="sys-room-status">{status}</span> : null}
      </div>
      <div className="sys-room-foot">
        <div className="sys-room-who">
          <div className="sys-room-line">
            <span className="sys-room-name">{shortName}</span>
            {person.number ? (
              <span className="sys-room-name sys-room-number">
                {person.number}
              </span>
            ) : null}
            {you ? (
              <span className="sys-room-you" aria-hidden="true">
                ({ROOM_TILE_TEXT.you})
              </span>
            ) : null}
          </div>
          {isMe ? (
            <span className="sys-room-meter" aria-hidden="true">
              <span className="sys-room-meter-fill" style={levelStyle} />
            </span>
          ) : null}
        </div>
        {glyphs ? <div className="sys-room-glyphs">{glyphs}</div> : null}
      </div>
    </div>
  );
}

function LiveTile(props: LiveProps) {
  const { connection = "good" } = props;
  const { level, speaking } = effectiveLive(props);
  const clips = clipCount(props.clipped);
  const signal = (
    <SystemIcon
      name={SIGNAL[connection].icon}
      size={16}
      label={SIGNAL[connection].title}
      {...tip({ text: SIGNAL[connection].title, drawnOnly: true })}
      className={`sys-room-signal sys-room-signal--${connection}`}
    />
  );
  return (
    <TileBody
      props={props}
      level={level}
      speaking={speaking}
      saving={props.saving}
      isMe={props.isMe}
      you={props.you}
      onPress={props.onPress}
      numeral={props.numeral}
      badges={
        props.alert || clips ? (
          <div className="sys-room-badges">
            {props.alert ? (
              <span className="sys-room-alert">
                <SystemIcon name="triangle-alert" size={16} />
              </span>
            ) : null}
            {clips ? (
              <span className="sys-room-clip" aria-hidden="true">
                <span className="sys-room-clip-word">Clipped </span>
                {clips}
              </span>
            ) : null}
          </div>
        ) : null
      }
      glyphs={
        <>
          {props.muted ? (
            <SystemIcon
              name="mic-off"
              size={16}
              label="Muted"
              {...tip({ text: "Muted", drawnOnly: true })}
            />
          ) : null}
          {props.notWearingHeadphones ? (
            <SystemIcon
              name="headphone-off"
              size={16}
              label="Not wearing headphones"
              {...tip({ text: "Not wearing headphones", drawnOnly: true })}
            />
          ) : null}
          {props.staleLink ? (
            <SystemIcon
              name="unlink"
              size={16}
              label={ROOM_TILE_TEXT.staleLinkTitle}
              {...tip({ text: ROOM_TILE_TEXT.staleLinkTitle, drawnOnly: true })}
            />
          ) : null}
          {props.cantHear ? (
            <SystemIcon
              name={cantHearMark(props.cantHear).icon}
              size={16}
              label={cantHearMark(props.cantHear).title}
              {...tip({
                text: cantHearMark(props.cantHear).title,
                drawnOnly: true,
              })}
            />
          ) : null}
          {props.listener ? (
            <>
              {/* Quiet when fine: a listener's good signal is not worth a glyph. */}
              {connection === "good" ? null : signal}
              <SystemIcon
                name="ear"
                size={16}
                label="Listening"
                {...tip({ text: "Listening", drawnOnly: true })}
              />
            </>
          ) : (
            signal
          )}
        </>
      }
    />
  );
}

/**
 * The live-room form of the shared person tile: 4:3, avatar whose ring is the
 * level, name, glyph cluster and badges. Presentational; the level arrives as
 * a prop and nothing animates yet.
 */
export function RoomTile(props: RoomTileProps) {
  if (props.presence === "placeholder") {
    return (
      <button
        type="button"
        className="sys-room-tile sys-room-tile--placeholder"
        onClick={props.onInvite}
      >
        <SystemIcon name="user-plus" size={20} />
        <span>{ROOM_TILE_TEXT.invite}</span>
      </button>
    );
  }
  if (props.presence === "live") return <LiveTile {...props} />;
  return (
    <TileBody
      props={props}
      numeral={props.numeral}
      glyphs={
        props.presence === "declined" || props.presence === "cantRecord" ? (
          <SystemIcon name="mic-off" size={16} />
        ) : null
      }
    />
  );
}

/** Avatar-only form for the listener row: 28 px and an ear glyph. */
export function ListenerAvatar({
  person,
  label,
}: {
  person: PersonData;
  /** Printed name when it differs from the person's, such as "You". */
  label?: string;
}) {
  const name = label ?? person.name;
  return (
    <li className="sys-room-listener">
      <PersonAvatar person={person} size={28} />
      <span className="sys-room-listener-glyph">
        <SystemIcon name="ear" size={12} />
      </span>
      <span className="sr-only">{`${name}, listening`}</span>
    </li>
  );
}

export function RoomTileSkeleton() {
  return (
    <div className="sys-room-tile sys-room-tile--skeleton" aria-hidden="true">
      <SkeletonBlock circle />
      <SkeletonBlock />
    </div>
  );
}

export function ListenerRow({ children }: { children: ReactNode }) {
  return (
    <ul className="sys-room-listeners" aria-label="Listening">
      {children}
    </ul>
  );
}
