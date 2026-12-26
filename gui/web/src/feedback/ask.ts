import { create } from "zustand";

/** A yes/no question before an action, answered in the app's own dialog. */
export type ConfirmQuestion = {
  kind: "confirm";
  /** Names the action and its target, e.g. "Find hits again?". */
  title: string;
  /** The consequence, in human terms. */
  message: string;
  /** The safe choice, shown first and focused, e.g. "Keep hits". */
  keepLabel: string;
  /** The action, shown last, e.g. "Find again". */
  actionLabel: string;
  /** Danger styling for an action that discards work; primary otherwise. */
  danger: boolean;
  /** One extra the action can also do, as an unticked checkbox. */
  option?: ConfirmOption;
};

export type ConfirmOption = {
  /** What ticking it also does. */
  label: string;
  /** Its consequence, shown under the label. */
  hint: string;
};

export type Question = ConfirmQuestion;

/** Go ahead (true, or "with-option" when its checkbox is ticked) or back out. */
export type Answer = boolean | "with-option" | null;

export type PendingQuestion = {
  id: number;
  question: Question;
  settle: (answer: Answer) => void;
};

/** The one open question. `AskDialog` renders it; a newer question cancels it. */
export const useAskStore = create<{ pending: PendingQuestion | null }>(() => ({
  pending: null,
}));

let nextId = 0;

function open(question: Question, settle: (answer: Answer) => void): void {
  const previous = useAskStore.getState().pending;
  nextId += 1;
  useAskStore.setState({ pending: { id: nextId, question, settle } });
  previous?.settle(null);
}

/** True when the person chooses the action; false when they keep, cancel or close. */
export function askConfirm(
  question: Omit<ConfirmQuestion, "kind" | "option">,
): Promise<boolean> {
  return new Promise((resolve) =>
    open({ kind: "confirm", ...question }, (answer) =>
      resolve(answer === true),
    ),
  );
}

/** `askConfirm` with a checkbox: null when backed out, else whether it was ticked. */
export function askConfirmWithOption(
  question: Omit<ConfirmQuestion, "kind">,
): Promise<{ ticked: boolean } | null> {
  return new Promise((resolve) =>
    open({ kind: "confirm", ...question }, (answer) =>
      resolve(answer ? { ticked: answer === "with-option" } : null),
    ),
  );
}

/** Settle question `id` if it is still open; a stale answer is ignored. */
export function answerQuestion(id: number, answer: Answer): void {
  const pending = useAskStore.getState().pending;
  if (pending?.id !== id) {
    return;
  }
  useAskStore.setState({ pending: null });
  pending.settle(answer);
}
