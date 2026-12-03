import {
  type ComposerEvent,
  composerPatch,
  reduceComposer,
} from "../state/composerSession";
import { useDawStore } from "../state/dawStore";
import { runPointerCommand } from "./pointer";

/**
 * The one way to change the composer session: reduces the event against the
 * live transport, stores the result, then does what the reducer asked of the
 * transport (pause for the comment, play on after it).
 */
export function dispatchComposer(event: ComposerEvent): void {
  const { composer, isPlaying, sourcePreview, releaseSourcePreview } =
    useDawStore.getState();
  const { state, effects } = reduceComposer(composer, event, {
    playing: isPlaying,
  });
  if (state !== composer) useDawStore.setState(composerPatch(state));
  if (
    event.type === "open" &&
    event.listen &&
    !isPlaying &&
    sourcePreview?.playing
  ) {
    releaseSourcePreview(sourcePreview.ownerId);
  }
  for (const _ of effects)
    runPointerCommand("transport.togglePlay", { episodeOnly: true });
}
