import { timesHead } from "../document/timesHead";
import {
  type ComposerEvent,
  composerPatch,
  reduceComposer,
} from "../state/composerSession";
import { useDawStore } from "../state/dawStore";
import { runPointerCommand } from "./pointer";

/** *event* with the step of History that a new draft's times were read at. */
function atHead(event: ComposerEvent): ComposerEvent {
  if (event.type === "open")
    return { ...event, anchor: { headId: timesHead(), ...event.anchor } };
  if (event.type === "type" && event.fresh)
    return { ...event, fresh: { headId: timesHead(), ...event.fresh } };
  return event;
}

/**
 * The one way to change the composer session: reduces the event against the
 * live transport, stores the result, then does what the reducer asked of the
 * transport (pause for the comment, play on after it).
 */
export function dispatchComposer(sent: ComposerEvent): void {
  const event = atHead(sent);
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
