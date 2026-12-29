import { useCallback, useEffect, useRef, useState } from "react";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { ProjectView } from "../types/project";
import { ApiError, errorMessage } from "../utils/apiError";

/**
 * Shared busy/error wrapper for inspector/panel mutations that hit the project API.
 *
 * `scope` is what is being edited, such as a clip. Its error shows only while it is; one that
 * comes back after another was picked is announced instead, unless another project is open.
 */
export function useProjectMutation<ErrorOwner extends string | number = never>(
  scope?: string,
  activeErrorOwner?: ErrorOwner,
  saysAfterClose = false,
): {
  busy: boolean;
  error: string | null;
  errorCode: string | null;
  setError: (msg: string | null, owner?: ErrorOwner) => void;
  run: <T>(fn: () => Promise<T>) => Promise<T | undefined>;
  refresh: () => Promise<ProjectView>;
  projectPath: string;
} {
  const { projectPath } = useDaw((s) => ({ projectPath: s.projectPath }));
  const [pending, setPending] = useState<readonly (string | undefined)[]>([]);
  const [failure, setFailure] = useState<{
    message: string;
    code: string | null;
    scope: string | undefined;
    owner?: ErrorOwner;
  } | null>(null);

  const shownScope = useRef(scope);
  useEffect(() => {
    shownScope.current = scope;
    return () => {
      if (saysAfterClose) shownScope.current = undefined;
    };
  }, [scope, saysAfterClose]);

  const setError = useCallback(
    (message: string | null, owner?: ErrorOwner) => {
      setFailure(
        message === null ? null : { message, code: null, scope, owner },
      );
    },
    [scope],
  );

  const refresh = useCallback(async () => {
    const next = await refreshDocumentProject(projectPath);
    return next;
  }, [projectPath]);

  const run = useCallback(
    async <T>(fn: () => Promise<T>): Promise<T | undefined> => {
      setPending((list) => [...list, scope]);
      setFailure(null);
      try {
        return await fn();
      } catch (e) {
        const shown = shownScope.current;
        const state = useDawStore.getState();
        if (shown !== scope && state.projectPath === projectPath)
          state.announceStatus(errorMessage(e), { tone: "error" });
        setFailure((now) =>
          shown !== scope && now?.scope === shown
            ? now
            : {
                message: errorMessage(e),
                code: e instanceof ApiError ? e.code : null,
                scope,
              },
        );
        return undefined;
      } finally {
        setPending((list) => {
          const at = list.indexOf(scope);
          return at < 0 ? list : list.filter((_, i) => i !== at);
        });
      }
    },
    [scope, projectPath],
  );

  const visible =
    failure !== null &&
    failure.scope === scope &&
    (failure.owner === undefined || failure.owner === activeErrorOwner)
      ? failure
      : null;

  return {
    busy: scope === undefined ? pending.length > 0 : pending.includes(scope),
    error: visible?.message ?? null,
    errorCode: visible?.code ?? null,
    setError,
    run,
    refresh,
    projectPath,
  };
}

/** `useProjectMutation` for one picked item. An error that comes once nothing is picked is announced too. */
export const useItemMutation = (item: string | undefined) =>
  useProjectMutation(item, undefined, true);
