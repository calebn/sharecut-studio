import { lazy, Suspense } from "react";
import { LoadBoundary, type LoadFailure } from "../LoadBoundary";
import { Button } from "../ui";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const VideoStudio = lazy(() =>
  import("./VideoStudio").then((m) => ({ default: m.VideoStudio })),
);

/** In the Video button's place, so a failure here leaves the studio and a recording alone. */
function VideoNotLoaded({ failure }: { failure: LoadFailure }) {
  return (
    <aside className="video-studio-host" aria-label="Video studio">
      <Button onClick={() => window.location.reload()}>
        {failure === "chunk"
          ? "Video didn't load. Reload"
          : "Video stopped working. Reload"}
      </Button>
    </aside>
  );
}

/**
 * Host-only `PODCAST_VIDEO`-gated Studio entry point (`VID-08` Slice 4):
 * renders `null` with zero DOM nodes and zero network calls when video is
 * disabled, for guests, on Home, or when no host episode is open. None of them
 * downloads its code either (#6513, DA-01).
 */
export function VideoStudioHost() {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <LoadBoundary cover={(failure) => <VideoNotLoaded failure={failure} />}>
      <Suspense fallback={null}>
        <VideoStudio hostPath={hostPath} />
      </Suspense>
    </LoadBoundary>
  ) : null;
}
