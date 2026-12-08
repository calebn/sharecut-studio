import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

/** One source-clock span the pre-compression de-bleed attenuated. */
export type DebleedBand = { start_s: number; end_s: number };

type ProjectJson = {
  meta?: { workspace_dir?: string };
  timeline: {
    tracks: {
      id: string;
      media?: { path?: string };
      debleed?: unknown;
    }[];
  };
};

/**
 * Give one track the de-bleed record that makes its automatic reduction bands
 * (#5631: bands live on `track.debleed.spans`; a clip's `off_speaker_mute_regions`
 * was removed with the legacy gate and is dropped on load).
 *
 * The record points at the track's own recording and is valid only while
 * `source_sha256` matches that file, so the hash is read from the workspace.
 */
export function attachDebleedBands(
  project: ProjectJson,
  trackId: string,
  bands: readonly DebleedBand[],
  depthDb = 18,
): void {
  const track = project.timeline.tracks.find((row) => row.id === trackId);
  const media = track?.media?.path;
  const workspace = project.meta?.workspace_dir;
  if (!track || !media || !workspace)
    throw new Error(`track ${trackId} has no recording in the workspace`);
  const source = fs.readFileSync(path.resolve(workspace, media));
  track.debleed = {
    path: media,
    source_sha256: crypto.createHash("sha256").update(source).digest("hex"),
    config_hash: "e2e-bleed-bands",
    regime: "spectral_plus_residual_expander",
    reduction_db: depthDb,
    spans: bands.map((band) => ({ ...band, depth_db: depthDb })),
  };
}
