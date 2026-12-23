import { useCallback, useState } from "react";
import {
  type CaptionFormat,
  type CaptionStyleId,
  type CropReframeAspect,
  renderVideoCaptions,
} from "../api";
import { useDawStore } from "../state/dawStore";
import {
  DocumentCommand,
  type SetCaptionsPayload,
} from "../types/documentCommands.generated";
import type {
  ProgramCaptionsView,
  ProgramView,
} from "../types/project.generated";
import { toastCopy } from "../utils/toastCatalog";
import {
  type CaptionRenderOptions,
  type CaptionSettingsDraft,
  type CaptionsDraft,
  clampNextCaptionLines,
  DEFAULT_CAPTION_RENDER,
  shownCaptionSettings,
} from "../video/captionPreview";
import {
  dropSentEdits,
  editOver,
  type LocalEdits,
  ownGet,
  queueSentEdits,
  shownEdits,
} from "../video/localEdits";
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import type { ReframeSnapshot } from "../video/videoReframeMath";
import type { RunReframeAction } from "./useReframeRequests";

export type ReframeCaptions = {
  readonly captions: CaptionsDraft;
  readonly savedCaptions: ProgramCaptionsView | null;
  readonly setCaptionsEnabled: (enabled: boolean) => void;
  readonly setCaptionsStyleId: (styleId: CaptionStyleId) => void;
  readonly stepCaptionsMaxLines: (delta: number) => void;
  readonly setCaptionsFormat: (fmt: CaptionFormat) => void;
  readonly setHighlightActiveWord: (highlight: boolean) => void;
  readonly saveCaptionsConfig: () => Promise<void>;
  readonly renderCaptions: () => Promise<void>;
};

/** The caption settings over what the Program holds, their save, and the caption file. */
export function useReframeCaptions(options: {
  readonly active: boolean;
  readonly projectPath: string;
  readonly aspect: CropReframeAspect;
  readonly program: ProgramView | null;
  readonly runAction: RunReframeAction;
  readonly patchSnapshot: (
    targetPath: string,
    patch: Partial<ReframeSnapshot>,
  ) => void;
}): ReframeCaptions {
  const { active, projectPath, aspect, program, runAction, patchSnapshot } =
    options;
  const [captionEdits, setCaptionEdits] = useState<
    Readonly<Record<string, LocalEdits<CaptionSettingsDraft>>>
  >({});
  const [captionRenderByPath, setCaptionRenderByPath] = useState<
    Readonly<Record<string, CaptionRenderOptions>>
  >({});

  const savedCaptions = program?.captions ?? null;
  const captionRender =
    ownGet(captionRenderByPath, projectPath) ?? DEFAULT_CAPTION_RENDER;
  const captions: CaptionsDraft = {
    ...shownCaptionSettings(savedCaptions),
    ...shownEdits(captionEdits, projectPath, program),
    ...captionRender,
  };

  const editCaptions = useCallback(
    (
      change: (cur: CaptionSettingsDraft) => Partial<CaptionSettingsDraft>,
    ): void => {
      if (!active) return;
      setCaptionEdits((prev) =>
        editOver(
          prev,
          projectPath,
          program,
          shownCaptionSettings(savedCaptions),
          change,
        ),
      );
    },
    [active, program, projectPath, savedCaptions],
  );
  const setCaptionsEnabled = useCallback(
    (enabled: boolean) => editCaptions(() => ({ enabled })),
    [editCaptions],
  );
  const setCaptionsStyleId = useCallback(
    (styleId: CaptionStyleId) => editCaptions(() => ({ styleId })),
    [editCaptions],
  );
  const stepCaptionsMaxLines = useCallback(
    (delta: number) => {
      if (!Number.isFinite(delta)) return;
      editCaptions((cur) => ({
        maxLines: clampNextCaptionLines(cur.maxLines, delta),
      }));
    },
    [editCaptions],
  );

  const updateCaptionRender = useCallback(
    (patch: Partial<CaptionRenderOptions>) => {
      if (!active) return;
      setCaptionRenderByPath((prev) => ({
        ...prev,
        [projectPath]: {
          ...(ownGet(prev, projectPath) ?? DEFAULT_CAPTION_RENDER),
          ...patch,
        },
      }));
    },
    [active, projectPath],
  );
  const setCaptionsFormat = useCallback(
    (fmt: CaptionFormat) => updateCaptionRender({ fmt }),
    [updateCaptionRender],
  );
  const setHighlightActiveWord = useCallback(
    (highlightActiveWord: boolean) =>
      updateCaptionRender({ highlightActiveWord }),
    [updateCaptionRender],
  );

  const saveCaptionsConfig = async (): Promise<void> => {
    const sent = shownEdits(captionEdits, projectPath, program);
    const payload: SetCaptionsPayload = {
      ...("enabled" in sent ? { enabled: sent.enabled } : {}),
      ...("styleId" in sent ? { style_id: sent.styleId } : {}),
      ...("maxLines" in sent ? { max_lines: sent.maxLines } : {}),
    };
    if (Object.keys(payload).length === 0) return;
    await runAction(
      (targetPath) =>
        sendVideoEdit(targetPath, DocumentCommand.SetCaptions, payload),
      (targetPath, reply) => {
        const over = useDawStore.getState().project?.video ?? null;
        setCaptionEdits((prev) =>
          reply.queued && over
            ? queueSentEdits(prev, targetPath, sent, { values: sent, over })
            : dropSentEdits(prev, targetPath, sent),
        );
        announceVideoEdit(reply, {
          done: toastCopy("captions.saved"),
          queued: toastCopy("captions.queued"),
        });
      },
    );
  };

  const renderCaptions = useCallback(async () => {
    await runAction(
      (targetPath, signal) =>
        renderVideoCaptions({
          projectPath: targetPath,
          fmt: captions.fmt,
          aspect,
          highlightActiveWord: captions.highlightActiveWord,
          signal,
        }),
      (targetPath, rendered) =>
        patchSnapshot(targetPath, { renderedCaptions: rendered }),
    );
  }, [
    aspect,
    captions.fmt,
    captions.highlightActiveWord,
    patchSnapshot,
    runAction,
  ]);

  return {
    captions,
    savedCaptions,
    setCaptionsEnabled,
    setCaptionsStyleId,
    stepCaptionsMaxLines,
    setCaptionsFormat,
    setHighlightActiveWord,
    saveCaptionsConfig,
    renderCaptions,
  };
}
