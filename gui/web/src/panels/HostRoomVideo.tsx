import { useEffect } from "react";
import { useLandscape } from "../hooks/useLandscape";
import { useViewportClass } from "../hooks/useViewportClass";
import { useModels } from "../models";
import {
  HOST_PARTICIPANT_ID,
  type HostRoom,
  hostRecordsMic,
  hostVideoLines,
  liveTakeOpen,
  NO_HOST_CAMERA,
  type RecordSnapshot,
  stoppedInTake,
  useHostRoomContext,
  useHostVideoRecording,
  useRecordHostStore,
} from "../record";
import { roomViewerWidth } from "../system/roomViewModel";
import { RecordRoomLiveVideo } from "./RecordRoomLiveVideo";

function CurrentRoomVideo({
  projectPath,
  room,
  snapshot,
}: {
  projectPath: string;
  room: HostRoom;
  snapshot: RecordSnapshot;
}) {
  const receivedAtMs = useRecordHostStore((s) => s.receivedAtMs);
  const slot = useRecordHostStore((s) => s.liveVideoSlot);
  const speaking = useRecordHostStore((s) => s.speakingIds);
  const state = useRecordHostStore((s) => s.hostVideo);
  const { faulty, overloaded } = useRecordHostStore((s) => s.hostCamera);
  const setHostCamera = useRecordHostStore((s) => s.setHostCamera);
  const viewerWidth = roomViewerWidth(useViewportClass(), useLandscape());
  const { writer, adapter, status } = useHostVideoRecording(
    projectPath,
    snapshot,
  );
  useEffect(() => () => setHostCamera(NO_HOST_CAMERA), [setHostCamera]);
  const takes = snapshot.takes ?? [];
  return (
    <RecordRoomLiveVideo
      slot={slot}
      snapshot={snapshot}
      snapshotReceivedAtMs={receivedAtMs}
      localParticipantId={HOST_PARTICIPANT_ID}
      online={!room.offline}
      viewerWidth={viewerWidth}
      people={speaking.map((id) => ({ id, speaking: true }))}
      liveMedia={room.capture.liveMedia}
      preflightAdapter={adapter}
      videoWriter={writer}
      holdRecording={state.held}
      onCameraChange={setHostCamera}
      recordingNote={({ cameraOn, preflight, load }) => (
        <HostRecordingNote
          lines={hostVideoLines({
            declined: !hostRecordsMic(snapshot),
            cameraOn,
            takeOpen: liveTakeOpen(snapshot.state),
            discarded: takes.length > 0 && takes.every((t) => t.discarded),
            takeIndex: snapshot.take_index,
            preflight,
            saving: state.saving,
            stuck: state.stuck,
            stopped: stoppedInTake(state, snapshot.take_index) ?? overloaded,
            status,
            faulty,
            load,
          })}
        />
      )}
    />
  );
}

function HostRecordingNote({ lines }: { lines: readonly string[] }) {
  return (
    <div role="status">
      {lines.map((line) => (
        <p key={line} className="record-live-video-meta">
          {line}
        </p>
      ))}
    </div>
  );
}

/**
 * The host's camera and its recording, for as long as the room is open (#6042).
 * It lives above the stages, like the microphone, so opening Edit stops neither;
 * its panel shows in the Record stage.
 */
export function HostRoomVideo({ projectPath }: { projectPath: string }) {
  const room = useHostRoomContext();
  const { video } = useModels();
  const snapshot = room?.snapshot;
  if (!video || !room || !snapshot?.video_enabled) return null;
  return (
    <CurrentRoomVideo
      key={`${projectPath}\n${snapshot.session_id}`}
      projectPath={projectPath}
      room={room}
      snapshot={snapshot}
    />
  );
}
