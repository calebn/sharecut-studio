import { useLayoutEffect } from "react";
import { useWaveformStatus } from "../waveform/statusStore";
import { type MediaRef, refKind } from "../waveform/types";
import type { LaneWaveformEnv } from "./waveformLaneEnv";

function LaneWaveformStatusBridge({
  env,
  projectPath,
  mediaRef,
}: {
  env: LaneWaveformEnv;
  projectPath: string;
  mediaRef: MediaRef;
}) {
  const kind = refKind(mediaRef);
  const entry = useWaveformStatus(projectPath, kind, mediaRef);
  env.publishStatus(projectPath, kind, mediaRef, entry, false);
  useLayoutEffect(() => {
    env.notifyStatus(kind, mediaRef);
  }, [env, projectPath, kind, mediaRef, entry]);
  return null;
}

/** Subscribe once per unique `mediaRef` in a `TrackLane` instead of per clip. */
export function LaneWaveformStatusBridges({
  env,
  projectPath,
  refs,
}: {
  env: LaneWaveformEnv;
  projectPath: string;
  refs: readonly MediaRef[];
}) {
  return (
    <>
      {refs.map((mediaRef) => (
        <LaneWaveformStatusBridge
          key={mediaRef}
          env={env}
          projectPath={projectPath}
          mediaRef={mediaRef}
        />
      ))}
    </>
  );
}
