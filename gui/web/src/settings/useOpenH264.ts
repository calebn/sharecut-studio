import { useCallback, useEffect, useRef, useState } from "react";
import {
  disableOpenH264,
  enableOpenH264,
  fetchOpenH264Status,
  type OpenH264StatusResponse,
  type OpenH264ViewPayload,
  uninstallOpenH264,
} from "../api";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { errorMessage, isAbortError } from "../utils/apiError";

export type OpenH264Action = "enable" | "disable" | "uninstall";

const LOAD_FAILED = "Couldn't read the video encoder status. Try again.";

export type OpenH264Model = {
  /** Null until the first status read ends, or when it failed. */
  view: OpenH264ViewPayload | null;
  /** The request that is running, if any. */
  busy: OpenH264Action | null;
  /** True while the person is being asked to confirm the Cisco download. */
  confirming: boolean;
  error: string | null;
  /** Turn on: asks first when the host needs the Cisco notice acknowledged, else enables at once. */
  requestEnable: () => void;
  confirmEnable: () => void;
  cancelConfirm: () => void;
  disable: () => void;
  uninstall: () => void;
};

/**
 * The OpenH264 opt-in. With `enabled` false it reads nothing and sends
 * nothing. A failed request keeps the last state the host reported.
 */
export function useOpenH264(enabled: boolean): OpenH264Model {
  const [view, setView] = useState<OpenH264ViewPayload | null>(null);
  const [action, setAction] = useState<OpenH264Action | null>(null);
  const [confirming, setConfirming] = useState(false);
  const { run: runMutation, setError, error } = useProjectMutation("openh264");
  const running = useRef(false);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    fetchOpenH264Status(controller.signal).then(
      (status) => setView(status.view),
      (failure: unknown) => {
        if (!isAbortError(failure))
          setError(errorMessage(failure, LOAD_FAILED));
      },
    );
    return () => controller.abort();
  }, [enabled, setError]);

  const run = useCallback(
    async (
      next: OpenH264Action,
      send: () => Promise<OpenH264StatusResponse>,
    ) => {
      if (running.current) return;
      running.current = true;
      setAction(next);
      setConfirming(false);
      try {
        const status = await runMutation(send);
        if (status) setView(status.view);
      } finally {
        running.current = false;
        setAction(null);
      }
    },
    [runMutation],
  );

  const requestEnable = () => {
    if (view?.requires_consent_ack) {
      setError(null);
      setConfirming(true);
      return;
    }
    void run("enable", () =>
      enableOpenH264({ acknowledgedCiscoNotice: false }),
    );
  };

  return {
    view,
    busy: action,
    confirming,
    error,
    requestEnable,
    confirmEnable: () =>
      void run("enable", () =>
        enableOpenH264({ acknowledgedCiscoNotice: true }),
      ),
    cancelConfirm: () => setConfirming(false),
    disable: () => void run("disable", disableOpenH264),
    uninstall: () => void run("uninstall", uninstallOpenH264),
  };
}
