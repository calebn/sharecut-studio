import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Button } from "../ui/Button";
import { BUSY_REASON } from "../ui/disabledReason";
import { isImeKey } from "../utils/imeKey";

export type InlineEditEnd = "enter" | "escape" | "blur";

const CHANGED_ELSEWHERE =
  "This changed elsewhere. Press Enter to save your draft.";

type EditActions = {
  save: () => void;
  cancel: (onDiscard?: () => void) => void;
};

function EditActionSlot({
  render,
  ...actions
}: EditActions & { render: (actions: EditActions) => ReactNode }) {
  return render(actions);
}

type Props = {
  /** Accessible name; the field shows no visible label. */
  label: string;
  /** The saved text. When it changes while someone types, the draft stays with a note and a way back to the saved text. */
  value: string;
  /** Called with a text that differs from `value`, on Enter and on blur. A parent that ignores it sees the same text sent again on the next end. Returning `false` refuses the text and the field shows `value` again. */
  onCommit: (value: string) => void | false;
  /** Trims the text on commit (or applies a custom normalizer) and shows the normalized text, so edge blanks do not stay in a field that saved nothing. */
  trim?: boolean | ((value: string) => string);
  /** After the field finishes by Enter, Escape or blur. A blur that follows Enter or Escape is not reported. */
  onEnd?: (how: InlineEditEnd) => void;
  /** Enter commits; Shift+Enter breaks the line. */
  multiline?: boolean;
  focusOnMount?: boolean;
  /** Sends text typed but not yet committed when the field unmounts, unless Enter or Escape already ended it. For a field whose stage can close under it. */
  commitOnUnmount?: boolean;
  /** What the text belongs to, such as a chapter. When the field shows another one or goes away, typed text is sent for the one it was typed for. */
  subject?: string;
  /** The id of text that says how to finish, such as a key hint. */
  describedBy?: string;
  placeholder?: string;
  /** The longest text the field takes. */
  maxLength?: number;
  readOnly?: boolean;
  className?: string;
  /** Keep the draft open while focus moves between the field and its actions. */
  group?: {
    wrapper: { className?: string; "data-field"?: string };
    renderActions: (actions: EditActions) => ReactNode;
  };
};

export function InlineEdit({
  label,
  value,
  onCommit,
  onEnd,
  trim = false,
  multiline = false,
  focusOnMount = false,
  commitOnUnmount = false,
  subject,
  describedBy,
  placeholder,
  maxLength,
  readOnly = false,
  className,
  group,
}: Props) {
  const lastSent = useRef<string | null>(null);
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  const [seenSubject, setSeenSubject] = useState(subject);
  const [draft, setDraft] = useState<"edited" | "conflict" | null>(null);
  const conflictId = useId();
  const normalize = (raw: string) =>
    typeof trim === "function" ? trim(raw) : trim ? raw.trim() : raw;
  const next = normalize(text);
  const conflict = draft === "conflict";
  if (subject !== seenSubject) {
    setSeenSubject(subject);
    setSeen(value);
    setText(value);
    setDraft(null);
  } else if (value !== seen) {
    setSeen(value);
    if (draft === null || next === value) {
      setText(value);
      if (draft !== null) setDraft(null);
    } else if (value !== lastSent.current) {
      setDraft("conflict");
    }
    lastSent.current = null;
  }
  const ended = useRef(false);
  const field = useRef<HTMLInputElement | HTMLTextAreaElement | null>(null);
  useEffect(() => {
    const el = field.current;
    if (!focusOnMount || !el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, [focusOnMount]);
  const commit = () => {
    if (readOnly || text === value) return;
    if (draft === "edited") setDraft(null);
    if (next === value) {
      setText(value);
      return;
    }
    if (next !== text) setText(next);
    lastSent.current = next;
    if (onCommit(next) === false) {
      setText(value);
      setDraft(null);
    }
  };
  const leave = useRef(() => {});
  useEffect(() => {
    leave.current = () => {
      if (!ended.current && draft === "edited" && !readOnly && next !== value)
        onCommit(next);
    };
  });
  const leaves = commitOnUnmount || subject !== undefined;
  // The cleanup runs before the effects of the render that shows the next one, so `leave` still
  // belongs to the last one.
  useEffect(() => {
    if (leaves) return () => leave.current();
  }, [leaves, subject]);
  const change = (next: string) => {
    ended.current = false;
    setDraft(normalize(next) === value ? null : (draft ?? "edited"));
    setText(next);
  };
  const discard = () => {
    ended.current = true;
    setText(value);
    if (draft !== null) setDraft(null);
  };
  const finish = (how: InlineEditEnd, onDiscard?: () => void) => {
    if (group && ended.current) return;
    if (how === "blur") {
      if (ended.current || conflict) return;
      if (readOnly) {
        if (text !== lastSent.current) {
          setText(value);
          if (draft !== null) setDraft(null);
        }
        return;
      }
    }
    if (readOnly) return;
    if (how === "escape") {
      discard();
      onDiscard?.();
    } else {
      if (group || how === "enter") ended.current = true;
      commit();
    }
    onEnd?.(how);
  };
  const keys = (event: React.KeyboardEvent) => {
    if (readOnly || isImeKey(event)) return;
    if (event.key === "Escape") {
      if (text !== value) event.preventDefault();
      finish("escape");
    } else if (event.key === "Enter" && !(multiline && event.shiftKey)) {
      event.preventDefault();
      finish("enter");
    }
  };
  const shared = {
    className: className ? `sys-inline-edit ${className}` : "sys-inline-edit",
    "aria-label": label,
    "aria-describedby": conflict
      ? [describedBy, conflictId].filter(Boolean).join(" ")
      : describedBy,
    value: text,
    placeholder,
    maxLength,
    readOnly,
    "aria-busy": readOnly || undefined,
    ref: (el: HTMLInputElement | HTMLTextAreaElement | null) => {
      field.current = el;
    },
    onKeyDown: keys,
    onFocus: () => {
      ended.current = false;
    },
    onBlur: group ? undefined : () => finish("blur"),
  };
  const editor = multiline ? (
    <textarea
      {...shared}
      rows={Math.min(6, Math.max(2, text.split("\n").length))}
      onChange={(event) => change(event.target.value)}
    />
  ) : (
    <input {...shared} onChange={(event) => change(event.target.value)} />
  );
  const content = (
    <>
      {editor}
      {draft === null ? null : (
        <p id={conflictId} className="sys-inline-edit-conflict" role="status">
          {conflict ? CHANGED_ELSEWHERE : null}
        </p>
      )}
      {conflict && (
        <Button
          disabledReason={readOnly ? BUSY_REASON : undefined}
          onClick={() => {
            discard();
            field.current?.focus();
          }}
        >
          Use saved text
        </Button>
      )}
    </>
  );
  if (!group) return content;
  return (
    <div
      {...group.wrapper}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) finish("blur");
      }}
    >
      {content}
      <EditActionSlot
        render={group.renderActions}
        save={() => finish("enter")}
        cancel={(onDiscard) => finish("escape", onDiscard)}
      />
    </div>
  );
}
