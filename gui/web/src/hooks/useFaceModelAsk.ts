import { useCallback, useState } from "react";
import { isModelNeeded, type ModelNeeded } from "../utils/apiError";

type Held<Request> = {
  readonly owner: string;
  readonly model: ModelNeeded;
  readonly request: Request;
};

/** An auto-frame that waits for the face model, for `FaceModelNeed` to offer. */
export type FaceModelAsk = {
  readonly model: ModelNeeded;
  readonly again: () => void;
};

/**
 * Runs an auto-frame, or offers to download the face model when the computer has none.
 * `findFaces` answers null then, and `held` keeps the request to run once the model is
 * there, or `drop` forgets it. A request that ran `again` throws the refusal instead, so it
 * can't ask in circles.
 */
export function useFaceModelAsk<Request>(owner: string) {
  const [held, setHeld] = useState<Held<Request> | null>(null);
  const findFaces = useCallback(
    async <Result>(
      find: () => Promise<Result>,
      request: Request,
      again: boolean,
      signal?: AbortSignal,
    ): Promise<Result | null> => {
      setHeld(null);
      try {
        return await find();
      } catch (failure: unknown) {
        if (again || signal?.aborted || !isModelNeeded(failure)) {
          throw failure;
        }
        setHeld({ owner, model: failure.model, request });
        return null;
      }
    },
    [owner],
  );
  const drop = useCallback(() => setHeld(null), []);
  return { held: held?.owner === owner ? held : null, findFaces, drop };
}
