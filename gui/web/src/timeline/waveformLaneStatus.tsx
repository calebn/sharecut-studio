import { useLayoutEffect } from "react";
import { useWaveformStatus } from "../waveform/statusStore";
import type { MediaRef, WaveformKind } from "../waveform/types";
import type { LaneWaveformEnv } from "./waveformLaneEnv";

function LaneWaveformStatusBridge({
  env,
  projectPath,
  kind,
  mediaRef,
}: {
  env: LaneWaveformEnv;
  projectPath: string;
  kind: WaveformKind;
  mediaRef: MediaRef;
}) {
  const entry = useWaveformStatus(projectPath, kind, mediaRef);
  env.publishStatus(projectPath, kind, mediaRef, entry, false);
  useLayoutEffect(() => {
    env.notifyStatus(kind, mediaRef);
  }, [env, projectPath, kind, mediaRef, entry]);
  return null;
}

/** Subscribe once per unique `(kind, mediaRef)` in a `TrackLane` instead of per clip. */
export function LaneWaveformStatusBridges({
  env,
  projectPath,
  kind,
  refs,
}: {
  env: LaneWaveformEnv;
  projectPath: string;
  kind: WaveformKind;
  refs: readonly MediaRef[];
}) {
  return (
    <>
      {refs.map((mediaRef) => (
        <LaneWaveformStatusBridge
          key={mediaRef}
          env={env}
          projectPath={projectPath}
          kind={kind}
          mediaRef={mediaRef}
        />
      ))}
    </>
  );
}
