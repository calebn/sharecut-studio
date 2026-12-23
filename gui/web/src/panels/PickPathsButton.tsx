import { useEffect, useRef } from "react";
import { pickVideoPaths } from "../api";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { useModels } from "../models";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { useStableCallback } from "../utils/useStableCallback";

const NO_WINDOW = "The file window didn't open. Type the path instead.";

/**
 * Fills a path field from the computer's own file window, since a browser never
 * tells a page where a file is. Key it by project: an answer for one that was
 * left is dropped. Renders nothing on a device without such a window.
 */
export function PickPathsButton({
  what,
  label,
  busy,
  scansNext = false,
  onPicked,
}: {
  readonly what: "files" | "folder";
  readonly label: string;
  readonly busy: boolean;
  /** The answer starts a scan, which disables the button for a while. */
  readonly scansNext?: boolean;
  readonly onPicked: (paths: readonly string[]) => void;
}) {
  const { canPickFolder } = useModels();
  const { busy: open, error, setError, run } = useProjectMutation();
  const button = useRef<HTMLButtonElement>(null);
  // A disabled button drops the keyboard.
  const returnFocus = useRef(false);
  useEffect(() => {
    if (busy || !returnFocus.current) return;
    returnFocus.current = false;
    if (document.activeElement === document.body) {
      button.current?.focus({ preventScroll: true });
    }
  }, [busy]);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  // The window can stay open for minutes: fill the field as it is by then.
  const picked = useStableCallback(onPicked);

  const pick = async () => {
    // Disabling the button instead would drop the keyboard's place.
    if (open) return;
    const answer = await run(() => pickVideoPaths(what));
    if (!answer || !mounted.current) return;
    if ("paths" in answer) {
      returnFocus.current =
        scansNext && document.activeElement === button.current;
      picked(answer.paths);
    } else if ("unavailable" in answer) setError(NO_WINDOW);
  };

  if (!canPickFolder) return null;
  return (
    <>
      <Button
        ref={button}
        disabledReason={busy ? BUSY_REASON : undefined}
        aria-busy={open || undefined}
        onClick={() => void pick()}
      >
        {label}
      </Button>
      {open ? (
        <span className="video-ingest-meta" role="status">
          The file window is open. It may be behind this one.
        </span>
      ) : null}
      <InlineError message={error} />
    </>
  );
}
