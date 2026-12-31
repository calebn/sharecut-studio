import { copyText } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { StatusRow } from "../../system/StatusRow";
import type { Fix } from "../../types/feedView";
import { toastCopy } from "../../utils/toastCatalog";
import { fieldOf } from "./feedLogic";
import type { KeptText } from "./useFeed";

/** Typed text that a newer value kept out of the listing: read it, save it after all, or copy it. */
export function FeedKeptText({
  kept: { key, text, reason },
  onAction,
  onDrop,
}: {
  kept: KeptText;
  onAction: (fix: Fix) => void;
  onDrop: (key: KeptText["key"]) => void;
}) {
  const { label } = fieldOf(key);
  const say = useDawStore.getState().announceStatus;
  return (
    <div className="fd-problem" role="alert">
      <StatusRow
        density="alert"
        state="needs-you"
        title={`Not saved: your ${label}`}
        detail={reason}
        action={{
          label: "Save mine",
          name: `Save mine as the ${label}`,
          onAction: () =>
            onAction({ kind: "edit", edit: { op: "set", key, value: text } }),
        }}
        secondaryAction={{
          label: "Copy",
          name: `Copy your ${label}`,
          onAction: () => {
            copyText(text).then(
              () => say(toastCopy("deliver.copied", `your ${label}`)),
              () =>
                say(toastCopy("deliver.copyFailed", `your ${label}`), {
                  tone: "error",
                }),
            );
          },
        }}
        tertiaryAction={{
          label: "Dismiss",
          name: `Dismiss your ${label}`,
          onAction: () => onDrop(key),
        }}
      />
      <p className="fd-kept-text">{text}</p>
    </div>
  );
}
