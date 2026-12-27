import { useCallback, useEffect, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import {
  DocumentCommand,
  type FramingBox,
} from "../types/documentCommands.generated";
import type { ProgramView } from "../types/project.generated";
import { ApiError, errorMessage, isCropChanged } from "../utils/apiError";
import { PROGRAM_REFUSAL_COPY, toastCopy } from "../utils/toastCatalog";
import {
  dropSentEdits,
  type EditsByKey,
  editOver,
  holdEdits,
  ownGet,
  queueSentEdits,
  shownEdits,
  takeBackEdits,
} from "../video/localEdits";
import {
  announceVideoEdit,
  sendVideoEdit,
  type VideoEditReply,
} from "../video/videoEdits";
import {
  asWireAspect,
  type CropScope,
  cameraCropFor,
  cropScope,
  type FramingDraft,
  framingBox,
  isSameCrop,
  type ShownCrop,
  savedCameraCrops,
  shownCameraCrop,
} from "../video/videoReframeMath";
import { programNow, programOf } from "./useReframeRequests";

/** Presses of the crop buttons and keys closer together than this are saved as one step. */
export const CROP_SETTLE_MS = 400;

/** The unsaved values of each crop, by `CropScope.key`. */
type CropEdits = EditsByKey<FramingDraft>;

/** Unsaved values of one crop. */
type CropValues = {
  readonly key: string;
  readonly sent: Partial<FramingDraft>;
};
/** One crop change to send, and the unsaved values it saves. */
type CropSave = CropValues & {
  /** What `key` holds once this is saved, to show while it waits offline. */
  readonly values: Partial<FramingDraft>;
  /** The shot that showed a camera's crop, whose unsaved values are saved with it. */
  readonly shot?: CropValues;
  readonly done: string;
  readonly send: (path: string) => Promise<VideoEditReply>;
};

/** A crop moved with the buttons or keys, until they rest. */
type PressedCrop = {
  readonly path: string;
  readonly at: CropScope;
  /** The crop that stays when nothing is sent: the one before the first press. */
  readonly before: ShownCrop;
  readonly framing: FramingDraft;
  readonly timer: number;
  /** Lets Undo go on, which waits for the save. */
  readonly landed: () => void;
  /** Why an older save of this crop failed, to say unless this one is sent. */
  readonly refusal: string | null;
};

/** The crop that a shot of the camera shows for one aspect; the camera's with `shotId` null. */
export const cropScopeOf = (
  edits: CropEdits,
  program: ProgramView | null,
  path: string,
  cameraId: string | null,
  shotId: string | null,
  aspect: ShownCrop["aspect"],
): CropScope =>
  cropScope(
    edits,
    program,
    path,
    cameraId,
    program?.shots.find(
      (shot) => shot.id === shotId && shot.cam === cameraId,
    ) ?? null,
    aspect,
  );

/** What a refusal says, without the ids that the host names. */
export const refusalOf = (failure: unknown) =>
  (failure instanceof ApiError && failure.code
    ? PROGRAM_REFUSAL_COPY[failure.code]
    : undefined) ?? errorMessage(failure);

/** The crop that an auto-frame was worked out over: the host keeps one that is newer. */
const insteadOf = (over: ShownCrop | null, aspect: FramingBox["aspect"]) =>
  over && { instead_of: framingBox(aspect, over) };

/** Has Undo wait for a save that is not sent yet. The answer lets it go on. */
function openSave(path: string): () => void {
  let landed = () => {};
  const save = new Promise<void>((resolve) => {
    landed = resolve;
  });
  void trackEditSave(path, save);
  return landed;
}

/** Saves the camera's crop for one aspect, or clears it. `at` is the crop on screen. */
function cameraSave(
  edits: CropEdits,
  at: CropScope,
  camera_id: string,
  aspect: FramingBox["aspect"],
  framing: FramingDraft | null,
  over: ShownCrop | null,
): CropSave {
  const now = programNow();
  const others = savedCameraCrops(now, camera_id).filter(
    (box) => box.aspect !== aspect,
  );
  const { cx, cy, zoom, whole } = shownCameraCrop(
    framing ?? cameraCropFor(others, aspect),
    aspect,
  );
  const values: FramingDraft = { cx, cy, zoom, whole };
  return {
    key: at.cameraKey,
    sent: shownEdits(edits, at.cameraKey, now),
    values,
    // A shot with its own crop does not take the camera's.
    ...(at.shotId === null || at.own
      ? {}
      : { shot: { key: at.key, sent: shownEdits(edits, at.key, now) } }),
    done: framing
      ? toastCopy("framing.savedForCamera", values)
      : toastCopy("framing.cameraCleared"),
    send: (path) =>
      sendVideoEdit(
        path,
        DocumentCommand.SetCameraFraming,
        framing
          ? {
              camera_id,
              framing: framingBox(aspect, values),
              ...insteadOf(over, aspect),
            }
          : { camera_id, clear: aspect },
      ),
  };
}

/** Saves the shot's crop for one aspect, or clears it with `framing` null. */
function shotSave(
  edits: CropEdits,
  at: CropScope,
  shot_id: string,
  aspect: FramingBox["aspect"],
  framing: FramingDraft | null,
  over: ShownCrop | null,
): CropSave {
  const { cx, cy, zoom, whole } = framing ?? at.cameraCrop;
  const values: FramingDraft = { cx, cy, zoom, whole };
  return {
    key: at.key,
    sent: shownEdits(edits, at.key, programNow()),
    values,
    done: framing
      ? toastCopy("framing.savedForShot", values)
      : toastCopy("framing.shotCleared"),
    send: (path) =>
      sendVideoEdit(path, DocumentCommand.SetShotFraming, {
        shot_id,
        // The shot can show another camera by the time this lands.
        ...(at.cameraId === null ? {} : { camera_id: at.cameraId }),
        ...(framing
          ? { framing: framingBox(aspect, values), ...insteadOf(over, aspect) }
          : { clear: aspect }),
      }),
  };
}

/**
 * The crops that are not saved yet, and their saves. A crop shows at once: one from the
 * buttons or keys is sent when they rest, any other right away. One that the host refuses
 * goes back to what the project holds, with the error.
 */
export function useCropSaves({
  clearErrors,
  reportSaveError,
}: {
  readonly clearErrors: () => void;
  readonly reportSaveError: (path: string, message: string) => void;
}) {
  const [edits, setEdits] = useState<CropEdits>({});
  /** The same as `edits` for an action that began in an older render. */
  const editsRef = useRef(edits);
  /** The newest save sent for each crop; an older one that ends later changes nothing on screen. */
  const newestRef = useRef(new Map<string, CropSave>());
  const runningRef = useRef(new Set<CropSave>());
  const pressedRef = useRef<PressedCrop | null>(null);
  const flushRef = useRef(() => {});

  const change = (next: (prev: CropEdits) => CropEdits) => {
    editsRef.current = next(editsRef.current);
    setEdits(editsRef.current);
  };
  const isSaving = (key: string) => {
    const newest = newestRef.current.get(key);
    return newest !== undefined && runningRef.current.has(newest);
  };

  /** Shows a crop that is never saved, as in 4:5. */
  const previewCrop = (at: CropScope, framing: FramingDraft): void =>
    change((prev) =>
      editOver(prev, at.key, programNow(), at.saved, () => framing),
    );

  /**
   * Shows a crop from the buttons or keys, and saves it once they rest. It belongs to
   * the shot it began on, also when the playhead leaves it.
   */
  const pressCrop = (
    path: string,
    at: CropScope,
    step: (cur: FramingDraft) => FramingDraft,
  ): void => {
    if (pressedRef.current?.at.key !== at.key) flushNow();
    const { cx, cy, zoom, whole } = at.crop;
    const framing = step({ cx, cy, zoom, whole });
    if (asWireAspect(at.crop.aspect)) {
      change((prev) => holdEdits(prev, at.key, framing));
    } else previewCrop(at, framing);
    const pressed = pressedRef.current;
    window.clearTimeout(pressed?.timer);
    pressedRef.current = {
      path,
      at,
      before: pressed?.before ?? at.crop,
      framing,
      timer: window.setTimeout(flushNow, CROP_SETTLE_MS),
      landed: pressed?.landed ?? openSave(path),
      refusal: pressed?.refusal ?? null,
    };
  };
  const flushNow = () => {
    const pressed = pressedRef.current;
    if (!pressed) return;
    pressedRef.current = null;
    window.clearTimeout(pressed.timer);
    void settleCrop(pressed).finally(pressed.landed);
  };
  useEffect(() => {
    flushRef.current = flushNow;
  });
  /** Saves the crop that the buttons or keys left, without waiting for them to rest. */
  const flushCrop = useCallback(() => flushRef.current(), []);
  useEffect(() => {
    window.addEventListener("pagehide", flushCrop);
    return () => {
      window.removeEventListener("pagehide", flushCrop);
      flushCrop();
    };
  }, [flushCrop]);

  const settleCrop = async ({
    path,
    at,
    before,
    framing,
    refusal,
  }: PressedCrop): Promise<void> => {
    const saves = asWireAspect(before.aspect) !== null && at.cameraId !== null;
    const same = isSameCrop({ ...before, ...framing }, before);
    if (saves && !same) {
      await saveCrop(path, at, at.shotId, framing);
      return;
    }
    // A crop that came back to a value still being saved stays until that save ends.
    if (saves && !isSaving(at.key)) {
      change((prev) => takeBackEdits(prev, at.key, framing));
    }
    if (refusal) reportSaveError(path, refusal);
    else if (programOf(path)) {
      useDawStore
        .getState()
        .announceStatus(toastCopy("framing.crop", framing), { toast: false });
    }
  };

  /**
   * Sends one crop change at once. The document queue keeps these in order, keeps
   * them when the window closes, and Undo waits for them.
   */
  const sendCrop = async (path: string, save: CropSave): Promise<void> => {
    const newest = newestRef.current;
    newest.set(save.key, save);
    runningRef.current.add(save);
    let reply: VideoEditReply;
    try {
      reply = await save.send(path);
    } catch (failure: unknown) {
      if (newest.get(save.key) !== save) return;
      throw failure;
    } finally {
      runningRef.current.delete(save);
    }
    const over = programOf(path);
    change((prev) => {
      const left = save.shot
        ? dropSentEdits(prev, save.shot.key, save.shot.sent)
        : prev;
      if (newest.get(save.key) !== save) return left;
      return reply.queued && over
        ? queueSentEdits(left, save.key, save.sent, {
            values: save.values,
            over,
          })
        : dropSentEdits(left, save.key, save.sent);
    });
    if (over) {
      announceVideoEdit(reply, {
        done: save.done,
        queued: toastCopy("framing.queued"),
      });
    }
  };

  /** The crop that shows without the values that are not sent, now and not when `at` was read. */
  const cropWithoutUnsent = (path: string, at: CropScope): ShownCrop => {
    const unsent = ownGet(editsRef.current, at.key)?.values ?? {};
    return cropScopeOf(
      takeBackEdits(editsRef.current, at.key, unsent),
      programOf(path),
      path,
      at.cameraId,
      at.shotId,
      at.crop.aspect,
    ).crop;
  };

  /**
   * Saves a crop to the shot, or to the camera with `shotId` null; `framing` null clears
   * theirs. One that is refused goes back. An auto-frame's comes with what it `found`, to say
   * with it, and does not replace a crop that is newer than `at`.
   */
  const saveCrop = async (
    path: string,
    at: CropScope,
    shotId: string | null,
    framing: FramingDraft | null,
    found?: string,
  ): Promise<void> => {
    const aspect = asWireAspect(at.crop.aspect);
    if (!aspect || !at.cameraId) return;
    // A shot with its own crop goes on showing it while the camera's is saved.
    if (framing && (shotId !== null || !at.own)) {
      change((prev) => holdEdits(prev, at.key, framing));
    }
    const over = found === undefined ? null : at.crop;
    const save = shotId
      ? shotSave(editsRef.current, at, shotId, aspect, framing, over)
      : cameraSave(editsRef.current, at, at.cameraId, aspect, framing, over);
    clearErrors();
    try {
      await sendCrop(
        path,
        found ? { ...save, done: `${found} ${save.done}` } : save,
      );
    } catch (failure: unknown) {
      const refusal = toastCopy("framing.saveFailed", refusalOf(failure));
      const pressed = pressedRef.current;
      if (pressed?.at.key === save.key) {
        // The crop pressed since is saved whole, so it makes this one good. Only one that
        // the project holds already is not sent.
        const before = cropWithoutUnsent(path, pressed.at);
        pressedRef.current = { ...pressed, before, refusal };
        return;
      }
      // Older saves of the same crop left their values to this one, also when it is a Clear.
      for (const { key, sent } of save.shot ? [save, save.shot] : [save]) {
        if (key !== pressed?.at.key && !isSaving(key)) {
          change((prev) => takeBackEdits(prev, key, sent));
        }
      }
      if (found !== undefined && isCropChanged(failure)) {
        useDawStore
          .getState()
          .announceStatus(`${found} ${toastCopy("framing.newerStays")}`, {
            toast: false,
          });
      } else reportSaveError(path, refusal);
    }
  };

  return {
    edits,
    editsNow: () => editsRef.current,
    /** The newest save sent for a crop, to tell whether another one came since. */
    newestSave: (key: string): unknown => newestRef.current.get(key),
    previewCrop,
    pressCrop,
    flushCrop,
    saveCrop,
  };
}
