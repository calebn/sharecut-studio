import { useState } from "react";
import { useDawStore } from "../state/dawStore";
import type { ProgramView } from "../types/project.generated";
import { announceVideoEdit, type VideoEditReply } from "../video/videoEdits";
import { useProjectMutation } from "./useProjectMutation";

type Picked<T> = {
  /** What it was picked for, and in which project. */
  readonly scope: string;
  readonly value: T;
  /** The Program when it was sent or queued: once that changes, the show has the answer. */
  readonly over?: ProgramView | null;
};

/** The Program of `path`, or undefined when another project is open now. */
function programOf(path: string) {
  const { project, projectPath } = useDawStore.getState();
  return projectPath === path ? (project?.video ?? null) : undefined;
}

/**
 * A choice that is saved as soon as it is picked. `picked` is shown over the saved one while
 * it is sent, and while it waits for a connection.
 */
export function useVideoPick<T>(name: string) {
  const projectPath = useDawStore((state) => state.projectPath);
  const program = useDawStore((state) => state.project?.video ?? null);
  const scope = `${name} ${projectPath}`;
  const { run, busy, error, setError } = useProjectMutation(scope);
  const [last, setLast] = useState<Picked<T> | null>(null);
  const live =
    last?.scope === scope && (last.over === undefined || last.over === program)
      ? last
      : null;

  const pick = async (
    value: T,
    send: () => Promise<VideoEditReply>,
    copy: Parameters<typeof announceVideoEdit>[1],
  ) => {
    const sent: Picked<T> = { scope, value };
    const before = live?.over === undefined ? null : live;
    setLast(sent);
    const reply = await run(send);
    const over = programOf(projectPath);
    setLast((now) =>
      now === sent ? (reply && over ? { ...sent, over } : before) : now,
    );
    if (!reply || !over) return;
    setError(null); // of a pick before this one
    announceVideoEdit(reply, copy);
  };

  return { picked: live?.value, pick, busy, error, projectPath };
}
