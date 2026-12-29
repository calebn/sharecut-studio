import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVideoManifest,
  type ShowPictureRow,
  type VideoManifestResponse,
} from "../api";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import type { CameraTimelines } from "../video/cameraTimeline";
import { buildMonitorAssetUrl } from "../video/monitorSlotMedia";
import { SHEET_SEC, type SheetUrlOf } from "../video/shotLane";
import { useCameraTimelines } from "./useCameraTimelines";

type Manifests = Readonly<Record<string, VideoManifestResponse>>;
/** What a file's manifest was read at: more is worth reading once more is built. */
type Read = { readonly built: number | null; readonly complete: boolean };

const NO_MANIFESTS: Manifests = {};

/**
 * What the row of camera shots and the phone's camera buttons draw their pictures from: the filmstrips that are
 * ready, and more of them while a surface that shows the picture has the host
 * build them. It starts no build itself, as it has no place to say so or to stop it.
 */
export function useShotLanePictures(projectPath: string): {
  readonly timelines: CameraTimelines | null;
  readonly picture: readonly ShowPictureRow[] | null;
  readonly sheetUrlOf: SheetUrlOf;
} {
  const { timelines, picture } = useCameraTimelines(true, projectPath, 0);
  const [manifests, setManifests] = useState(NO_MANIFESTS);
  const readsRef = useRef(new Map<string, Read>());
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
      const read = readsRef.current.get(fp);
      // The first word on a build asks again: the previews may be cleared since. So
      // may a build that is behind the last one.
      if (read && now === null) return;
      if (read && now !== null && read.built !== null) {
        if (now === read.built) return;
        if (read.complete && now > read.built) {
          readsRef.current.set(fp, { ...read, built: now });
          return;
        }
      }
      fetchVideoManifest(projectPath, fp, controller.signal).then(
        (manifest) => {
          if (controller.signal.aborted) return;
          readsRef.current.set(fp, {
            built: now,
            complete:
              manifest.sprites.length * SHEET_SEC >= manifest.duration_sec,
          });
          setManifests((prev) => ({ ...prev, [fp]: manifest }));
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
        Object.values(manifests).flatMap((manifest) =>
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
    [manifests],
  );
  const sheetUrlOf = useCallback<SheetUrlOf>(
    (quickFp, sheetIndex) =>
      urls.get(`${quickFp}:${String(sheetIndex)}`) ?? null,
    [urls],
  );
  return { timelines, picture, sheetUrlOf };
}
