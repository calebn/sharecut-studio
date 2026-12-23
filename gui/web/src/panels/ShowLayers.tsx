import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import type { AspectRatio } from "../video/compositorLayout";
import type { MonitorOverlayPreviewBundle } from "../video/monitorOverlays";
import { MonitorCaptions } from "./MonitorCaptions";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";

/** What an export puts over the cameras: b-roll, stills and name titles, then captions. */
export function ShowLayers({
  projectPath,
  aspect,
  overlays,
  captions,
  prepare,
  reloadEpoch,
  playheadSec,
  phone,
}: {
  readonly projectPath: string;
  readonly aspect: AspectRatio;
  readonly overlays: MonitorOverlayPreviewBundle | null;
  /** Whether to show the show's captions. */
  readonly captions: boolean;
  readonly prepare: VideoPrepareModel;
  readonly reloadEpoch: number;
  /** Fixes them to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
  /** Plays b-roll from the smallest files, as a phone does its cameras. */
  readonly phone?: boolean;
}) {
  return (
    <>
      {overlays ? (
        <ConnectedVideoMonitorOverlayLayers
          projectPath={projectPath}
          reloadEpoch={reloadEpoch}
          prepare={prepare}
          bundle={overlays}
          aspectRatio={aspect}
          explicitPlayheadSec={playheadSec}
          phone={phone}
        />
      ) : null}
      {captions ? (
        <MonitorCaptions
          projectPath={projectPath}
          aspect={aspect}
          playheadSec={playheadSec}
        />
      ) : null}
    </>
  );
}
