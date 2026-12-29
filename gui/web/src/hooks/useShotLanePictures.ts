import { useCallback, useEffect, useMemo } from "react";
import { fetchVideoManifest, type ShowPictureRow } from "../api";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import type {
  FileManifestRead,
  ProgramSession,
} from "../state/programSessionSlice";
import type { CameraTimelines } from "../video/cameraTimeline";
import { buildMonitorAssetUrl } from "../video/monitorSlotMedia";
import { SHEET_SEC, type SheetUrlOf } from "../video/shotLane";
import { useCameraTimelines } from "./useCameraTimelines";

const NO_MANIFESTS: ProgramSession["fileManifests"] = {};

function complete({ manifest }: FileManifestRead): boolean {
  return manifest.sprites.length * SHEET_SEC >= manifest.duration_sec;
}

function keepRead(projectPath: string, fp: string, read: FileManifestRead) {
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.hostPath !== projectPath) return;
  patchProgramSession({
    fileManifests: { ...programSession.fileManifests, [fp]: read },
  });
}

/**
 * What the row of camera shots and the phone's camera buttons draw their pictures from:
 * the filmstrips that are ready, and more of them while a surface that shows the picture
 * has the host build them. Each file is read once for both. It starts no build itself, as it has no place to say so or to stop it.
 */
export function useShotLanePictures(projectPath: string): {
  readonly timelines: CameraTimelines | null;
  readonly picture: readonly ShowPictureRow[] | null;
  readonly sheetUrlOf: SheetUrlOf;
} {
  const { timelines, picture } = useCameraTimelines(true, projectPath, 0);
  const reads = useDawStore(
    (s) => s.programSession?.fileManifests ?? NO_MANIFESTS,
  );
  const files = useMemo(
    () =>
      [
        ...new Set(Object.values(timelines ?? {}).flatMap((row) => row.files)),
      ].join("\n"),
    [timelines],
  );
  const reloads = useDawStore((s) => s.programSession?.timelineReloads ?? 0);
  /** How far the build of each file is, as text: most answers change nothing. */
  const builds = useDawStore((s) =>
    files
      .split("\n")
      .map(
        (fp) =>
          s.programSession?.previewBuild.find((row) => row.quick_fp === fp)
            ?.done ?? "",
      )
      .join("\n"),
  );

  useEffect(() => {
    if (files === "") return undefined;
    const controller = new AbortController();
    const built = builds
      .split("\n")
      .map((done) => (done === "" ? null : Number(done)));
    files.split("\n").forEach((fp, index) => {
      const now = built[index] ?? null;
      const read = useDawStore.getState().programSession?.fileManifests[fp];
      // The first word on a build asks again: the previews may be cleared since. So
      // may a build that is behind the last one.
      if (read && now === null) return;
      if (read && now !== null && read.built !== null) {
        if (now === read.built) return;
        if (complete(read) && now > read.built) {
          keepRead(projectPath, fp, { ...read, built: now });
          return;
        }
      }
      fetchVideoManifest(projectPath, fp, controller.signal).then(
        (manifest) => {
          if (controller.signal.aborted) return;
          keepRead(projectPath, fp, { manifest, built: now });
        },
        // Its shots keep their names. More of a build, or a Refresh, asks again.
        () => undefined,
      );
    });
    return () => controller.abort();
  }, [builds, files, projectPath, reloads]);

  const urls = useMemo(
    () =>
      new Map(
        Object.values(reads).flatMap(({ manifest }) =>
          manifest.sprites.map((sheet) => {
            const url = buildMonitorAssetUrl(
              manifest.quick_fp,
              sheet.asset_key,
            );
            return [
              `${manifest.quick_fp}:${String(sheet.sheet_index)}`,
              url && withSessionTokenQuery(url),
            ] as const;
          }),
        ),
      ),
    [reads],
  );
  const sheetUrlOf = useCallback<SheetUrlOf>(
    (quickFp, sheetIndex) =>
      urls.get(`${quickFp}:${String(sheetIndex)}`) ?? null,
    [urls],
  );
  return { timelines, picture, sheetUrlOf };
}
