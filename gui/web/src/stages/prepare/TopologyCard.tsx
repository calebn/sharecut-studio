import { useCallback, useEffect, useRef, useState } from "react";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { useDawStore } from "../../state/dawStore";
import { Card } from "../../system/Card";
import { SystemIcon } from "../../system/SystemIcon";
import { Button } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import { startSoloSpanPreview, stopSoloSpanPreview } from "./soloSpanPreview";
import type {
  TopologyCardAction,
  TopologyCardModel,
  TopologyPreviewClip,
} from "./topologyModel";

export type TopologyCardsProps = {
  cards: readonly TopologyCardModel[];
};

function TopologyActionButton({
  action,
  extractBusy,
  onRun,
}: {
  action: TopologyCardAction;
  extractBusy: boolean;
  onRun: (action: TopologyCardAction) => void;
}) {
  const reason =
    action.id === "extract_with_peer" && extractBusy
      ? "Separating bleed from mixed tracks now."
      : action.disabledReason;
  const note = useDisabledReasonNote(reason, "sys-topology-action-note");

  return (
    <div className="sys-topology-action">
      <Button
        variant={action.recommended ? "primary" : "default"}
        disabledReason={reason}
        {...note.describedBy}
        onClick={() => onRun(action)}
      >
        {action.label}
      </Button>
      {note.note ??
        (action.note ? (
          <p className="sys-topology-action-note">{action.note}</p>
        ) : null)}
    </div>
  );
}

/**
 * Plain-language Prepare findings for combined call recordings, duplicate
 * recordings, and loud bleed (#5839). Renders nothing when empty.
 */
export function TopologyCards({ cards }: TopologyCardsProps) {
  const [playingClipId, setPlayingClipId] = useState<string | null>(null);
  const previewToken = useRef<number | null>(null);
  const isPlaying = useDawStore((s) => s.isPlaying);
  const pipelineJob = useDawStore((s) => s.pipelineJob);
  const extractBusy =
    pipelineJob?.only_step === "debleed_tracks" &&
    (pipelineJob.status === "queued" || pipelineJob.status === "running");

  const stopPreview = useCallback(() => {
    const token = previewToken.current;
    if (token === null) return;
    stopSoloSpanPreview(token);
  }, []);

  useEffect(() => {
    if (!isPlaying && playingClipId !== null) {
      stopPreview();
    }
  }, [isPlaying, playingClipId, stopPreview]);

  useEffect(() => () => stopPreview(), [stopPreview]);

  const toggleClip = useCallback(
    (card: TopologyCardModel, clip: TopologyPreviewClip) => {
      const store = useDawStore.getState();
      if (playingClipId === clip.id && store.isPlaying) {
        store.setIsPlaying(false);
        return;
      }
      const started = startSoloSpanPreview({
        trackId: card.previewTrackId,
        start: clip.start,
        end: clip.end,
        onStop: () => {
          previewToken.current = null;
          setPlayingClipId(null);
        },
      });
      if (started.status === "disabled") {
        store.announceStatus(started.reason, { tone: "error" });
        return;
      }
      previewToken.current = started.token;
      setPlayingClipId(clip.id);
    },
    [playingClipId],
  );

  const runAction = useCallback(
    (action: TopologyCardAction) => {
      if (action.disabledReason) return;
      if (action.id === "extract_with_peer" && extractBusy) return;
      if (action.id === "replace_with_solo_file") {
        runPointerCommand("media.import", { trackId: action.trackId });
        return;
      }
      if (action.id === "extract_with_peer") {
        runPointerCommand("track.extractBleed", {
          trackId: action.trackId,
          peerId: action.peerId,
        });
        return;
      }
      void executePointerCommand("track.muteToggle", {
        trackId: action.peerId,
      });
    },
    [extractBusy],
  );

  if (cards.length === 0) return null;

  return (
    <div className="sys-topology-list" data-topology-cards>
      {cards.map((card) => (
        <Card key={card.key} tone="hint" title={card.title}>
          <p className="sys-topology-message">{card.message}</p>
          {card.previewClips.length > 0 ? (
            <div className="sys-topology-preview">
              {card.previewClips.map((clip) => {
                const active = playingClipId === clip.id && isPlaying;
                return (
                  <Button
                    key={clip.id}
                    aria-pressed={active}
                    onClick={() => toggleClip(card, clip)}
                  >
                    <SystemIcon name={active ? "pause" : "play"} size={14} />
                    {active ? "Stop" : clip.label}
                  </Button>
                );
              })}
            </div>
          ) : null}
          <div className="sys-topology-actions">
            {card.actions.map((action) => (
              <TopologyActionButton
                key={action.id}
                action={action}
                extractBusy={extractBusy}
                onRun={runAction}
              />
            ))}
          </div>
        </Card>
      ))}
    </div>
  );
}
