import { useCallback, useState } from "react";
import { autoReframeCamera } from "../api";
import { isModelNeeded, type ModelNeeded } from "../utils/apiError";

type FindFacesParams = Parameters<typeof autoReframeCamera>[0];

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
 * Auto-frame, or the offer to download the face model when the computer has none.
 * `findFaces` answers null then, and `held` keeps the request to run once the model is
 * there, or `drop` forgets it. A request that ran `again` throws the refusal instead, so it
 * can't ask in circles.
 */
export function useFaceModelAsk<Request>(owner: string) {
  const [held, setHeld] = useState<Held<Request> | null>(null);
  const findFaces = useCallback(
    async (params: FindFacesParams, request: Request, again: boolean) => {
      setHeld(null);
      try {
        return await autoReframeCamera(params);
      } catch (failure: unknown) {
        if (again || params.signal?.aborted || !isModelNeeded(failure)) {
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
