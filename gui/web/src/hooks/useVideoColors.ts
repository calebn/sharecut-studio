import { useEffect, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { ProgramColorsView } from "../types/project.generated";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import {
  dropSentEdits,
  type EditsByKey,
  editOver,
  holdEdits,
  type LocalEdits,
  liveQueued,
  ownGet,
  queueSentEdits,
  shownEdits,
} from "../video/localEdits";
import { sameVideoColors, USUAL_VIDEO_COLORS } from "../video/videoColors";
import {
  announceVideoEdit,
  sendVideoEdit,
  type VideoEditReply,
} from "../video/videoEdits";

type Colors = Partial<ProgramColorsView>;

/** A color panel can report every shade of a drag as a pick. The last one is saved. */
const PICK_PAUSE_MS = 300;

/** The Program of `path`, or null when another project is open now. */
function programOf(path: string) {
  const { project, projectPath } = useDawStore.getState();
  return projectPath === path ? (project?.video ?? null) : null;
}

/** The show's colors as picked here, saved one change after the other. */
export function useVideoColors() {
  const projectPath = useDawStore((state) => state.projectPath);
  const program = useDawStore((state) => state.project?.video ?? null);
  const [edits, setEdits] = useState<EditsByKey<ProgramColorsView>>({});
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{
    readonly path: string;
    readonly message: string;
  } | null>(null);
  /** The same as `edits` for a save that began in an older render. */
  const latest = useRef(edits);
  /** What is picked and not sent yet, by project. */
  const due = useRef(new Map<string, Colors>());
  const pause = useRef<number | undefined>(undefined);
  const saving = useRef(false);

  const update = (next: EditsByKey<ProgramColorsView>) => {
    latest.current = next;
    setEdits(next);
  };

  const send = async (path: string, colors: Colors) => {
    const before = programOf(path);
    const waiting = liveQueued(ownGet(latest.current, path), before)?.values;
    const reset = sameVideoColors(
      { text: "", box: "", highlight: "", ...colors },
      USUAL_VIDEO_COLORS,
    );
    let reply: VideoEditReply | null = null;
    try {
      reply = await sendVideoEdit(
        path,
        DocumentCommand.SetVideoColors,
        reset ? { clear: true } : colors,
      );
    } catch (error) {
      setFailure({ path, message: errorMessage(error) });
    }
    const over = programOf(path);
    let queued: LocalEdits<ProgramColorsView>["queued"];
    if (reply?.queued && over) {
      queued = { values: { ...waiting, ...colors }, over };
    } else if (!reply && waiting && before) {
      queued = { values: waiting, over: before };
    }
    update(
      queued
        ? queueSentEdits(latest.current, path, colors, queued)
        : dropSentEdits(latest.current, path, colors),
    );
    if (reply && over) {
      announceVideoEdit(reply, {
        done: toastCopy("videoColors.saved"),
        queued: toastCopy("videoColors.queued"),
      });
    }
  };
  /** Sends what is picked. A pick during a save goes after it, once its own pause is over. */
  const save = async () => {
    window.clearTimeout(pause.current);
    pause.current = undefined;
    if (saving.current) return;
    saving.current = true;
    setBusy(true);
    try {
      while (pause.current === undefined) {
        const [next] = due.current;
        if (!next) break;
        due.current.delete(next[0]);
        await send(...next);
      }
    } finally {
      saving.current = false;
      setBusy(false);
    }
  };

  const saveNow = useRef(save);
  useEffect(() => {
    saveNow.current = save;
  });
  useEffect(
    () => () => {
      if (pause.current !== undefined) void saveNow.current();
    },
    [],
  );

  /** Shows a shade on the way to a pick. */
  const show = (colors: Colors) => {
    if (!program) return;
    const { colors: saved } = program;
    update(editOver(latest.current, projectPath, program, saved, () => colors));
  };
  const pick = (colors: Colors) => {
    setFailure(null);
    update(holdEdits(latest.current, projectPath, colors));
    due.current.set(projectPath, {
      ...due.current.get(projectPath),
      ...colors,
    });
    window.clearTimeout(pause.current);
    pause.current = window.setTimeout(() => void save(), PICK_PAUSE_MS);
  };

  return {
    colors: program && {
      ...program.colors,
      ...shownEdits(edits, projectPath, program),
    },
    busy,
    error: failure?.path === projectPath ? failure.message : null,
    show,
    pick,
  };
}
