import { useCallback, useEffect, useMemo, useState } from "react";
import { type OptionalOutputId, OUTPUT_TITLE } from "./outputLogic";
import type { DeliverNotices } from "./useDeliverNotices";

type SkipHandler = (
  id: OptionalOutputId,
  skip: boolean,
) => Promise<void | (() => Promise<void>)> | void;

/**
 * Manages optional-output Skip/Include toggling, local standalone state,
 * optimistic updates, and the Undo toast.
 */
export function useSkipOutput({
  deliverSkip,
  onSkipOutput,
  notices,
}: {
  deliverSkip?: readonly OptionalOutputId[];
  onSkipOutput?: SkipHandler;
  notices: DeliverNotices;
}) {
  const [localSkip, setLocalSkip] = useState<readonly OptionalOutputId[]>(
    () => deliverSkip ?? [],
  );
  const [optimistic, setOptimistic] = useState<{
    id: OptionalOutputId;
    skip: boolean;
  } | null>(null);

  useEffect(() => {
    if (deliverSkip !== undefined) setOptimistic(null);
  }, [deliverSkip]);

  const effectiveSkip = useMemo<readonly OptionalOutputId[]>(() => {
    const base = deliverSkip ?? localSkip;
    if (!optimistic) return base;
    return optimistic.skip
      ? base.includes(optimistic.id)
        ? base
        : [...base, optimistic.id]
      : base.filter((item) => item !== optimistic.id);
  }, [deliverSkip, localSkip, optimistic]);

  const toggleSkip = useCallback(
    (id: OptionalOutputId, skip: boolean) => {
      const title = OUTPUT_TITLE[id];
      const msg = skip ? `Skipped ${title}` : `Included ${title}`;
      const revertLocal = () => {
        if (deliverSkip === undefined) {
          setLocalSkip((prev) =>
            !skip
              ? prev.includes(id)
                ? prev
                : [...prev, id]
              : prev.filter((item) => item !== id),
          );
        }
      };

      if (!onSkipOutput) {
        setLocalSkip((prev) =>
          skip
            ? prev.includes(id)
              ? prev
              : [...prev, id]
            : prev.filter((item) => item !== id),
        );
        notices.notify(
          msg,
          () => {
            revertLocal();
            return skip ? `Included ${title}` : `Skipped ${title}`;
          },
          { undoLabel: "Undo skip" },
        );
        return;
      }

      setOptimistic({ id, skip });
      void Promise.resolve(onSkipOutput(id, skip)).then(
        (undoFn) => {
          notices.notify(
            msg,
            () => {
              setOptimistic({ id, skip: !skip });
              const undoCall = undoFn ? undoFn() : onSkipOutput(id, !skip);
              void Promise.resolve(undoCall).catch((err: unknown) => {
                setOptimistic(null);
                notices.refuse(
                  err instanceof Error ? err.message : "Could not undo skip.",
                );
              });
            },
            { undoLabel: "Undo skip" },
          );
        },
        (err: unknown) => {
          setOptimistic(null);
          notices.refuse(
            err instanceof Error ? err.message : "Could not update output.",
          );
        },
      );
    },
    [deliverSkip, onSkipOutput, notices],
  );

  return { effectiveSkip, toggleSkip };
}
