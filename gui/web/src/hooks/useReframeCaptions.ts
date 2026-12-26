import { useRef, useState } from "react";
import {
  type CaptionFileResponse,
  type CaptionFormat,
  type CaptionStyleId,
  type CropReframeAspect,
  makeCaptionFile as writeCaptionFile,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { editSavesInFlight } from "../state/documentSendOrder";
import type { DawState } from "../state/types";
import {
  DocumentCommand,
  type SetCaptionsPayload,
} from "../types/documentCommands.generated";
import type { ProgramView } from "../types/project.generated";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import {
  CAPTION_STYLES,
  type CaptionRenderOptions,
  type CaptionSettingsDraft,
  type CaptionsDraft,
  canMarkWord,
  clampNextCaptionLines,
  DEFAULT_CAPTION_RENDER,
  shownCaptionSettings,
} from "../video/captionPreview";
import {
  dropSentEdits,
  type EditsByKey,
  holdEdits,
  liveQueued,
  ownGet,
  queueSentEdits,
  shownEdits,
  takeBackEdits,
} from "../video/localEdits";
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import type {
  MadeCaptionFile,
  ReframeSnapshot,
} from "../video/videoReframeMath";
import {
  programNow,
  programOf,
  type RunReframeAction,
} from "./useReframeRequests";

export type ReframeCaptions = {
  readonly captions: CaptionsDraft;
  /** The file made with the settings on screen, until the show is edited. It stays on disk. */
  readonly captionFile: CaptionFileResponse | null;
  readonly setCaptionsEnabled: (enabled: boolean) => void;
  readonly setCaptionsStyleId: (styleId: CaptionStyleId) => void;
  readonly stepCaptionsMaxLines: (delta: number) => void;
  readonly setCaptionsFormat: (fmt: CaptionFormat) => void;
  readonly setHighlightActiveWord: (highlight: boolean) => void;
  readonly makeCaptionFile: () => Promise<void>;
};

/**
 * Moves with every edit and Undo, here or anywhere else, but not with a new mix. A crop
 * change moves it too.
 */
const editHeadOf = (s: DawState) =>
  s.project?.history?.edit_head_id ?? s.project?.history?.head_id;

/** The caption settings, each saved as soon as it changes, and the caption file. */
export function useReframeCaptions(options: {
  readonly active: boolean;
  readonly projectPath: string;
  readonly aspect: CropReframeAspect;
  readonly program: ProgramView | null;
  readonly madeCaptionFile: MadeCaptionFile | null;
  readonly runAction: RunReframeAction;
  readonly clearErrors: () => void;
  readonly reportSaveError: (path: string, message: string) => void;
  readonly patchSnapshot: (
    targetPath: string,
    patch: Partial<ReframeSnapshot>,
  ) => void;
}): ReframeCaptions {
  const {
    active,
    projectPath,
    aspect,
    program,
    madeCaptionFile,
    runAction,
    clearErrors,
    reportSaveError,
    patchSnapshot,
  } = options;
  const editHead = useDawStore(editHeadOf);
  const [edits, setEdits] = useState<EditsByKey<CaptionSettingsDraft>>({});
  /** The same as `edits` for a save that began in an older render. */
  const latest = useRef(edits);
  /** The newest save of each setting; an older one that ends later changes nothing on screen. */
  const newest = useRef(new Map<string, symbol>());
  /** Counts the changes, so a file made before the last one is not offered. */
  const changes = useRef(0);
  const [captionRenderByPath, setCaptionRenderByPath] = useState<
    Readonly<Record<string, CaptionRenderOptions>>
  >({});

  const chosenRender =
    ownGet(captionRenderByPath, projectPath) ?? DEFAULT_CAPTION_RENDER;
  const captionRender: CaptionRenderOptions = {
    ...chosenRender,
    highlightActiveWord:
      chosenRender.highlightActiveWord && canMarkWord(chosenRender.fmt),
  };
  const captions: CaptionsDraft = {
    ...shownCaptionSettings(program?.captions ?? null),
    ...shownEdits(edits, projectPath, program),
    ...captionRender,
  };

  const update = (next: EditsByKey<CaptionSettingsDraft>) => {
    latest.current = next;
    setEdits(next);
  };

  const dropFile = (path: string) => {
    changes.current += 1;
    patchSnapshot(path, { madeCaptionFile: null });
  };

  /** Sends one setting at once. The document queue keeps the saves in order. */
  const save = async <Field extends keyof CaptionSettingsDraft>(
    field: Field,
    change: (cur: CaptionSettingsDraft[Field]) => CaptionSettingsDraft[Field],
    toSend: (value: CaptionSettingsDraft[Field]) => {
      readonly payload: SetCaptionsPayload;
      readonly done: string;
    },
  ): Promise<void> => {
    if (!active) return;
    const now = programNow();
    const shown: CaptionSettingsDraft = {
      ...shownCaptionSettings(now?.captions ?? null),
      ...shownEdits(latest.current, projectPath, now),
    };
    const value = change(shown[field]);
    if (value === shown[field]) return;
    const path = projectPath;
    const sent: Partial<CaptionSettingsDraft> = { [field]: value };
    const { payload, done } = toSend(value);
    const key = `${path}\0${field}`;
    const mine = Symbol(field);
    newest.current.set(key, mine);
    update(holdEdits(latest.current, path, sent));
    dropFile(path);
    clearErrors();
    try {
      const reply = await sendVideoEdit(
        path,
        DocumentCommand.SetCaptions,
        payload,
      );
      const over = programOf(path);
      if (newest.current.get(key) === mine) {
        const waiting = liveQueued(ownGet(latest.current, path), over)?.values;
        update(
          reply.queued && over
            ? queueSentEdits(latest.current, path, sent, {
                values: { ...waiting, ...sent },
                over,
              })
            : dropSentEdits(latest.current, path, sent),
        );
      }
      if (over) {
        announceVideoEdit(reply, {
          done,
          queued: toastCopy("captions.queued"),
        });
      }
    } catch (failure: unknown) {
      if (newest.current.get(key) !== mine) return;
      update(takeBackEdits(latest.current, path, sent));
      reportSaveError(
        path,
        toastCopy("captions.saveFailed", errorMessage(failure)),
      );
    }
  };

  const setCaptionsEnabled = (enabled: boolean) =>
    void save(
      "enabled",
      () => enabled,
      () => ({
        payload: { enabled },
        done: toastCopy("captions.turned", enabled),
      }),
    );
  const setCaptionsStyleId = (styleId: CaptionStyleId) =>
    void save(
      "styleId",
      () => styleId,
      () => ({
        payload: { style_id: styleId },
        done: toastCopy(
          "captions.style",
          CAPTION_STYLES.find(({ id }) => id === styleId)?.label ?? styleId,
        ),
      }),
    );
  const stepCaptionsMaxLines = (delta: number) =>
    void save(
      "maxLines",
      (cur) => clampNextCaptionLines(cur, delta),
      (lines) => ({
        payload: { max_lines: lines },
        done: toastCopy("captions.lines", lines),
      }),
    );

  const updateCaptionRender = (patch: Partial<CaptionRenderOptions>) => {
    if (!active) return;
    dropFile(projectPath);
    setCaptionRenderByPath((prev) => ({
      ...prev,
      [projectPath]: {
        ...(ownGet(prev, projectPath) ?? DEFAULT_CAPTION_RENDER),
        ...patch,
      },
    }));
  };
  const setCaptionsFormat = (fmt: CaptionFormat) =>
    updateCaptionRender({ fmt });
  const setHighlightActiveWord = (highlightActiveWord: boolean) =>
    updateCaptionRender({ highlightActiveWord });

  const { fmt, highlightActiveWord } = captionRender;
  const makeCaptionFile = () => {
    const before = changes.current;
    return runAction(
      async (targetPath, signal) => {
        // The file is written from the saved settings.
        await editSavesInFlight(targetPath);
        const editHead = editHeadOf(useDawStore.getState());
        const file = await writeCaptionFile({
          projectPath: targetPath,
          fmt,
          aspect,
          highlightActiveWord,
          signal,
        });
        return { file, editHead };
      },
      (targetPath, made) => {
        if (changes.current === before) {
          patchSnapshot(targetPath, { madeCaptionFile: made });
        }
      },
    );
  };

  return {
    captions,
    captionFile:
      madeCaptionFile?.editHead === editHead &&
      madeCaptionFile?.file.fmt === fmt &&
      madeCaptionFile.file.aspect === aspect
        ? madeCaptionFile.file
        : null,
    setCaptionsEnabled,
    setCaptionsStyleId,
    stepCaptionsMaxLines,
    setCaptionsFormat,
    setHighlightActiveWord,
    makeCaptionFile,
  };
}
