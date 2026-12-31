import { ModelNeedRow } from "../../models";
import { SessionGroup } from "../../system/SessionGroup";
import { SourceCard } from "../../system/SourceCard";
import { useSourceReorder } from "../../system/useSourceReorder";
import type { PrepareSession, SourceActions } from "./prepareTypes";

type SessionSourcesProps = {
  session: PrepareSession;
  /** Position of the session's first card among all cards, so "Voice N" is unique. */
  firstIndex: number;
  /** Lower-case names that more than one voice has, across every session. Only the control names use it. */
  repeated?: ReadonlySet<string>;
  actions: SourceActions;
  onTarget?: (target: PrepareSession["target"]) => void;
};

/** One recording session and its Source cards. The stage owns the one hand-off. */
export function SessionSources({
  session,
  firstIndex,
  repeated,
  actions,
  onTarget,
}: SessionSourcesProps) {
  const { sources } = session;
  const gripFor = useSourceReorder((id, to) => {
    const target = sources[to];
    if (target) actions.onReorder(id, target.id);
  });
  const here = new Map<string, number>();
  for (const source of sources) {
    const key = source.name.trim().toLowerCase();
    if (key) here.set(key, (here.get(key) ?? 0) + 1);
  }
  const voiceName = (id: string): { id: string; name: string }[] => {
    const at = sources.findIndex((source) => source.id === id);
    if (at < 0) return [];
    const name = sources[at]!.name.trim();
    const voice = `voice ${firstIndex + at}`;
    const twice =
      (here.get(name.toLowerCase()) ?? 0) > 1 ||
      repeated?.has(name.toLowerCase());
    return [{ id, name: !name ? voice : twice ? `${name}, ${voice}` : name }];
  };
  return (
    <SessionGroup
      title={session.title}
      people={session.people}
      takes={session.takes}
      duration={session.duration}
      target={session.target}
      targetLocked={session.targetLocked}
      targetFor={session.title}
      onTarget={onTarget}
      status={session.status}
      progress={session.progress}
    >
      {sources.length === 0
        ? undefined
        : sources.map((source, at) => {
            const { model: needed, mergeInto, ...card } = source;
            const key = source.name.trim().toLowerCase();
            const sameNameAs =
              source.sameNameAs ??
              ((here.get(key) ?? 0) > 1 ? source.name.trim() : undefined);
            return (
              <SourceCard
                key={source.id}
                {...card}
                modelAsk={needed ? <ModelNeedRow model={needed} /> : undefined}
                sourceId={source.id}
                sameNameAs={sameNameAs}
                nameElsewhere={
                  !sameNameAs && repeated?.has(key)
                    ? source.name.trim()
                    : undefined
                }
                index={firstIndex + at}
                onName={(name) => actions.onName(source.id, name)}
                onRemove={() => actions.onRemove(source.id)}
                onHear={() => actions.onHear(source.id)}
                onSplit={() => actions.onSplit(source.id)}
                onCancelSplit={() => actions.onCancelSplit(source.id)}
                onRetry={() => actions.onRetry(source.id)}
                onDetails={() => actions.onDetails(source.id)}
                onReplace={() => actions.onReplace(source.id)}
                grip={sources.length > 1 ? gripFor(source.id) : undefined}
                onDropAudio={
                  actions.onDropAudio
                    ? (files) => actions.onDropAudio?.(source.id, files)
                    : undefined
                }
                onDropHover={
                  actions.onDropHover
                    ? (over) => actions.onDropHover?.(source.id, over)
                    : undefined
                }
                mergeInto={mergeInto?.flatMap(voiceName)}
                onMerge={(into) => actions.onMerge(source.id, into)}
                onMoveUp={
                  at > 0 ? () => actions.onMove(source.id, "up") : undefined
                }
                onMoveDown={
                  at < sources.length - 1
                    ? () => actions.onMove(source.id, "down")
                    : undefined
                }
              />
            );
          })}
    </SessionGroup>
  );
}
