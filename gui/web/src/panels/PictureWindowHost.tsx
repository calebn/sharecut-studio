import { lazy, Suspense, useEffect } from "react";
import { createPortal } from "react-dom";
import { passKeysFrom } from "../keymap/listener";
import { LoadBoundary } from "../LoadBoundary";
import { useDaw } from "../state/useDaw";
import { pressOncePerHold } from "../ui/pressOnce";
import { closePictureWindow, usePictureWindow } from "../video/pictureWindow";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const PictureWindowBody = lazy(() =>
  import("./ShowPicture").then((m) => ({ default: m.PictureWindowBody })),
);

const STOPPED =
  "The picture stopped working. Close this window to put it back.";

/**
 * Draws the show's picture in its own window while that is open, on every stage.
 * The window closes with the episode it shows.
 */
export function PictureWindowHost() {
  const view = usePictureWindow();
  const hostPath = useHostVideoProjectPath();
  const hasCameras = useDaw((s) => (s.project?.video?.cameras.length ?? 0) > 0);
  const name = useDaw((s) => s.project?.meta.name ?? null);
  const shows = hostPath !== null && hasCameras;
  useEffect(() => {
    if (view && !shows) closePictureWindow();
  }, [view, shows]);
  useEffect(() => closePictureWindow, []);
  useEffect(() => (view ? passKeysFrom(view) : undefined), [view]);
  useEffect(() => (view ? pressOncePerHold(view.document) : undefined), [view]);
  useEffect(() => {
    if (view) view.document.title = name ? `Picture | ${name}` : "Picture";
  }, [view, name]);
  return view && shows
    ? createPortal(
        <LoadBoundary cover={() => <main>{STOPPED}</main>}>
          <Suspense fallback={null}>
            <PictureWindowBody key={hostPath} projectPath={hostPath} />
          </Suspense>
        </LoadBoundary>,
        view.document.body,
      )
    : null;
}
