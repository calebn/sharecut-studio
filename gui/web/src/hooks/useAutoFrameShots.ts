import { useState } from "react";
import { JobCancelledError, type WireReframeAspect } from "../api";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { isAbortError } from "../utils/apiError";
import { runAutoFrameShots } from "../video/runVideoFilesJob";
import { useRunningVideoJob } from "../video/useRunningVideoJob";
import { type FaceModelAsk, useFaceModelAsk } from "./useFaceModelAsk";
import { useProjectMutation } from "./useProjectMutation";

/** Which shots to frame: those of one camera, or of all with null. */
export type AutoFrameShotsRequest = {
  readonly aspect: WireReframeAspect;
  readonly cameraId: string | null;
};

export type AutoFrameShotsModel = {
  /** The one that runs now, also when an earlier visit started it. */
  readonly job: PipelineJobSnapshot | null;
  /** From the press until the job is over. */
  readonly busy: boolean;
  /** What the last one did, in the host's words. */
  readonly result: string | null;
  readonly error: string | null;
  /** Set while it waits for the face model. */
  readonly faceModelAsk: FaceModelAsk | null;
  readonly run: (request: AutoFrameShotsRequest) => Promise<void>;
  readonly cancelFailed: (message: string) => void;
};

/** Frames every shot by itself around its faces, as a job that goes on when the tab is closed. */
export function useAutoFrameShots(projectPath: string): AutoFrameShotsModel {
  const [said, setSaid] = useState<{
    readonly projectPath: string;
    readonly line: string;
  } | null>(null);
  const job = useRunningVideoJob("video_frame", projectPath, () => {});
  const { held, findFaces } =
    useFaceModelAsk<AutoFrameShotsRequest>(projectPath);
  const started = useProjectMutation(`auto-frame-shots:${projectPath}`);

  const start = async (request: AutoFrameShotsRequest, again: boolean) => {
    setSaid(null);
    await started.run(async () => {
      try {
        const line = await findFaces(
          () => runAutoFrameShots({ projectPath, ...request }),
          request,
          again,
        );
        if (line !== null) setSaid({ projectPath, line });
      } catch (failure: unknown) {
        if (!(failure instanceof JobCancelledError) && !isAbortError(failure)) {
          throw failure;
        }
      }
    });
  };

  return {
    job,
    busy: job !== null || started.busy,
    result: said?.projectPath === projectPath ? said.line : null,
    error: started.error,
    faceModelAsk: held && {
      model: held.model,
      again: () => void start(held.request, true),
    },
    run: (request) => start(request, false),
    cancelFailed: started.setError,
  };
}
