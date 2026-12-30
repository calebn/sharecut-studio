import {
  type ReactNode,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { isGuestSession } from "../../../shareMode";
import {
  type FixTextDraft,
  FixTextField,
  type FixTextVia,
} from "../../../stages/edit/FixTextField";
import { useDawStore } from "../../../state/dawStore";
import { wordsPending } from "../../../state/selectionSlice";
import type { ScriptPaneHandle } from "../../../system/ScriptPane";
import type { FixTextVia as AskedVia } from "../../../system/scriptGesture";
import type { ScriptSpan } from "../../../system/scriptPieces";
import { reportDetachedWordFailure } from "../../../transcript/detachedWordFailure";
import { submitWordCorrection } from "../../../transcript/wordCorrection";
import {
  announceFix,
  askWordListOffer,
} from "../../../transcript/wordListOffer";
import type { ProjectView } from "../../../types/project";
import { errorMessage } from "../../../utils/apiError";
import { toastCopy } from "../../../utils/toastCatalog";
import { transcriptWordRange } from "../../../utils/transcript";
import { useStableCallback } from "../../../utils/useStableCallback";
import { joinWords } from "../../../utils/wordSpacing";
import { keepWordBreaks } from "./keepWordBreaks";
import { judgeWithScriptModel } from "./registerTranscriptSelectionFollower";
import { type ScriptModel, type ScriptWordRef } from "./scriptModel";

export const FIX_ACROSS_TRACKS =
  "Fix text works on one speaker at a time. Select words from one speaker.";
export const FIX_NOT_IN_A_ROW =
  "Fix text works on words that were said one after another. Select fewer words.";
export const FIX_CUT_TEXT = "Text that was cut out cannot be fixed.";
export const FIX_MOVED = "That text changed. Close this and try again.";
const FIX_SENDING = "This fix is still being saved.";
export const FIX_OFF = "Fix text is not available now.";
export const FIX_CLOSED =
  "Fix text closed because the Script changed. Your edit was not saved.";

export type ScriptFixTextProps = {
  editing: ScriptSpan | null;
  renderEditor: (span: ScriptSpan) => ReactNode;
  /** Left out when the viewer may not fix text. */
  onFixText: ((span: ScriptSpan, via: AskedVia) => void) | undefined;
};

/**
 * The words Fix text opened on, by their numbers in `named`. An edit from
 * elsewhere can renumber them, so a pin follows its words into each new project
 * (`followed`) and is never read against a project it was not named in.
 */
type Pinned = {
  first: ScriptWordRef & { wordIndex: number };
  last: ScriptWordRef & { wordIndex: number };
  named: ProjectView;
  /** The words as the field opened on them. The server compares them, joined with a space each. */
  heard: readonly string[];
};

const textOf = ({ first, last }: Pinned, project: ProjectView) =>
  transcriptWordRange(project, first.trackId, first.wordIndex, last.wordIndex, {
    sourceId: first.sourceId,
  })?.text;

/** The pin in `next`: itself while its words are not there yet, or null when they are gone or read differently. */
function followed(pin: Pinned, next: ProjectView): Pinned | null {
  if (wordsPending(next)) return pin;
  const { first, last } = pin;
  const judged = judgeWithScriptModel(
    pin.named,
    {
      kind: "transcriptRange",
      trackId: first.trackId,
      sourceId: first.sourceId,
      startWordIndex: first.wordIndex,
      endWordIndex: last.wordIndex,
    },
    next,
  );
  if (judged.kind === "wait") return pin;
  if (judged.kind === "clear") return null;
  if (judged.kind === "keep")
    return textOf(pin, next) === textOf(pin, pin.named)
      ? { ...pin, named: next }
      : null;
  return {
    first: { ...first, wordIndex: judged.startWordIndex },
    last: { ...last, wordIndex: judged.endWordIndex },
    named: next,
    heard: pin.heard,
  };
}

type FocusClaim = {
  input: HTMLInputElement;
  scriptBody: HTMLElement;
} | null;

type FocusAfter =
  | {
      kind: "retirement";
      index: number;
      input: HTMLInputElement;
      scriptBody: HTMLElement;
      tries: number;
    }
  | {
      kind: "retry";
      index: number;
      doc: Document;
      anchor: Element | null;
      tries: number;
    };

/**
 * The field open on the last Script and what was typed in it, so a shell change
 * that remounts the Script (a rotation to another layout) or an edit from
 * elsewhere that remounts the field keeps both. A Script takes it when it mounts.
 */
let held: {
  projectPath: string;
  pin: Pinned;
  draft: FixTextDraft | null;
} | null = null;

/** Drop the held field; for tests that start from a clean Script. */
export function forgetHeldFixText(): void {
  held = null;
}

const addressable = (
  ref: ScriptWordRef | undefined,
): ref is ScriptWordRef & { wordIndex: number } =>
  ref !== undefined && ref.wordIndex !== null;

/**
 * Fix text on the Script (Enter, F2 or a double-tap on words). It is the
 * host's and an Editor guest's. A phrase is one correction on
 * one track, so a span across tracks is refused before the field opens, and so
 * is one that holds cut-out words or words of two places in the recording. Commit sends the words the field opened with
 * as the expected text; a refusal keeps the field open with the reason under
 * it. When Tab fixes the text, the jump to the next unsure word is announced
 * together with the fix and focus follows the jump.
 */
export function useScriptFixText(
  model: ScriptModel,
  texts: readonly string[],
  pane: RefObject<ScriptPaneHandle | null>,
  enabled: boolean,
  loading: boolean,
  say: (message: string) => void,
  onTab: () => number | undefined,
): ScriptFixTextProps {
  const [taken] = useState(() =>
    held?.projectPath === useDawStore.getState().projectPath ? held : null,
  );
  const [pinned, setPinnedState] = useState<Pinned | null>(
    () => taken?.pin ?? null,
  );
  // The words of a fix that is being sent change under it, which is no reason to close.
  const [sending, setSending] = useState(false);
  const setPinned = (pin: Pinned | null, draft: FixTextDraft | null = null) => {
    held = pin
      ? {
          projectPath: useDawStore.getState().projectPath,
          pin,
          draft,
        }
      : null;
    setPinnedState(pin);
  };
  // A field opened before the right was lost must not come back with it. While
  // the words load the field is put away with its typing, and it opens again with them.
  const wasEnabled = useRef(enabled);
  if (enabled) wasEnabled.current = true;
  const closedUnsaved = useRef(false);
  if (!enabled && !loading && wasEnabled.current && pinned !== null) {
    closedUnsaved.current = true;
    setPinned(null);
  }
  const project = useDawStore((s) => s.project);
  if (pinned !== null && project && project !== pinned.named) {
    const pin = followed(pinned, project);
    if (pin !== null && pin !== pinned) {
      setPinned(pin, held?.pin === pinned ? held.draft : null);
    } else if (pin === null && !sending && !closedUnsaved.current) {
      closedUnsaved.current = true;
      setPinned(null);
    }
  }
  useEffect(() => {
    if (!closedUnsaved.current) return;
    closedUnsaved.current = false;
    say(FIX_CLOSED);
  });
  const enabledNow = useRef(enabled);
  enabledNow.current = enabled;
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const focusAfter = useRef<FocusAfter | null>(null);

  const editing = useMemo<ScriptSpan | null>(() => {
    if (!pinned) return null;
    const start = model.indexOf(pinned.first, "first");
    const end = model.indexOf(pinned.last, "last");
    return start === undefined || end === undefined || end < start
      ? null
      : { start, end };
  }, [pinned, model]);

  const close = (focusIndex: number, claim: FocusClaim = null) => {
    focusAfter.current =
      claim !== null && claim.input.ownerDocument.activeElement === claim.input
        ? { kind: "retirement", index: focusIndex, ...claim, tries: 0 }
        : null;
    setPinned(null);
  };
  // The editor's span unmounts, so the host puts focus back on a word. A word
  // the pane does not draw yet gets one more render to arrive.
  useLayoutEffect(() => {
    const want = focusAfter.current;
    if (editing !== null || want === null) return;
    if (want.kind === "retirement") {
      const active = want.input.ownerDocument.activeElement;
      const retiredToScriptStop =
        active instanceof Element &&
        want.scriptBody.contains(active) &&
        active.closest("[data-stop]") !== null;
      if (
        active !== want.input &&
        active !== want.input.ownerDocument.body &&
        active !== want.scriptBody &&
        !retiredToScriptStop
      ) {
        focusAfter.current = null;
        return;
      }
      if (pane.current?.focusWord(want.index) || want.tries >= 2) {
        focusAfter.current = null;
      } else {
        focusAfter.current = {
          kind: "retry",
          index: want.index,
          doc: want.input.ownerDocument,
          anchor: active,
          tries: want.tries + 1,
        };
      }
      return;
    }
    if (want.doc.activeElement !== want.anchor) {
      focusAfter.current = null;
      return;
    }
    if (pane.current?.focusWord(want.index) || want.tries >= 2) {
      focusAfter.current = null;
    } else {
      focusAfter.current = { ...want, tries: want.tries + 1 };
    }
  });

  const onFixText = useStableCallback((span: ScriptSpan) => {
    if (sending) {
      useDawStore.getState().announceStatus(FIX_SENDING, { tone: "error" });
      return;
    }
    const refs = model.refs.slice(span.start, span.end + 1);
    const first = refs[0];
    const last = refs[refs.length - 1];
    const announce = (message: string) =>
      useDawStore.getState().announceStatus(message, { tone: "error" });
    let cut = false;
    for (let at = span.start; at <= span.end; at++) cut ||= model.isCut(at);
    if (cut) {
      announce(FIX_CUT_TEXT);
      return;
    }
    const lane = (ref: ScriptWordRef) => `${ref.trackId}:${ref.sourceId}`;
    if (
      !addressable(first) ||
      !addressable(last) ||
      refs.some((ref) => lane(ref) !== lane(first))
    ) {
      announce(FIX_ACROSS_TRACKS);
      return;
    }
    // A part that was moved here, or a hidden word between two of these: the
    // server takes a run of words, and would find other text in it.
    if (refs.some((ref, at) => ref.wordIndex !== first.wordIndex + at)) {
      announce(FIX_NOT_IN_A_ROW);
      return;
    }
    const { project: named } = useDawStore.getState();
    const heard = texts.slice(span.start, span.end + 1);
    if (named) setPinned({ first, last, named, heard });
  });

  const commit = useStableCallback(
    async (
      pin: Pinned,
      typed: string | null,
      via: FixTextVia,
    ): Promise<void | string> => {
      const where = model.indexOf(pin.first, "first") ?? 0;
      const active = via === "blur" ? null : document.activeElement;
      let claim: FocusClaim = null;
      if (
        active instanceof HTMLInputElement &&
        active.classList.contains("sys-edit-fix")
      ) {
        const scriptBody = active.closest<HTMLElement>(".sys-script-body");
        if (scriptBody) claim = { input: active, scriptBody };
      }
      if (typed === null) {
        close(where, claim);
        return;
      }
      if (!enabledNow.current) return FIX_OFF;
      // A field that was mounted again meanwhile must not send the fix twice.
      if (sending) return FIX_SENDING;
      // The words are still where the field opened on them.
      if (editing === null) return FIX_MOVED;
      const original = pin.heard.join(" ");
      const text = keepWordBreaks(pin.heard, typed);
      const { projectPath, projectEpoch } = useDawStore.getState();
      const detachedFailure = Object.freeze({
        projectPath,
        trackId: pin.first.trackId,
        sourceId: pin.first.sourceId,
        wordIndex: pin.first.wordIndex,
        word: Object.freeze({
          text: original,
          suppressed: false,
          ignored: false,
          audibility_locked: false,
        }),
        action: "fix" as const,
      });
      const offer = askWordListOffer({
        projectPath,
        projectEpoch,
        heard: original,
        corrected: text,
      });
      let head: Awaited<ReturnType<typeof submitWordCorrection>>;
      setSending(true);
      try {
        head = await submitWordCorrection(
          projectPath,
          pin.first.trackId,
          pin.first.wordIndex,
          pin.last.wordIndex,
          text,
          original,
          pin.first.sourceId,
        );
      } catch (reason) {
        setSending(false);
        offer?.cancel();
        const current = useDawStore.getState();
        const guest = isGuestSession(current.projectPath, current.guestMode);
        if (
          current.projectPath !== projectPath ||
          current.projectEpoch !== projectEpoch
        )
          return errorMessage(reason, undefined, { guest });
        const message = errorMessage(reason, undefined, { guest });
        if (mounted.current) {
          say(`Text not fixed. ${message}`);
        } else {
          reportDetachedWordFailure({ ...detachedFailure, failure: reason });
        }
        return message;
      }
      setSending(false);
      // The toast carries Undo for the fix; Tab's own note then says only the jump.
      void announceFix(
        toastCopy("script.textFixed", typed),
        {
          undo: head,
          returnFocus: () => pane.current?.wordStop(where) ?? null,
        },
        offer,
      );
      // The right was lost while the correction was sent: it is written, but the
      // Script no longer moves the reader.
      if (!enabledNow.current) {
        setPinned(null);
        return;
      }
      if (via === "tab") {
        const landed =
          claim !== null &&
          claim.input.ownerDocument.activeElement === claim.input
            ? onTab()
            : undefined;
        close(landed ?? where, claim);
        return;
      }
      close(where, claim);
    },
  );

  // The Fix text command (F2, the verb) asks for the words it was run on.
  const request = useDawStore((s) => s.transcriptInlineEditRequest);
  useEffect(() => {
    if (!request) return;
    const store = useDawStore.getState();
    store.setTranscriptInlineEditRequest(null);
    if (!enabledNow.current || request.projectPath !== store.projectPath)
      return;
    const lane = {
      trackId: request.trackId,
      sourceId: request.sourceId ?? null,
    };
    const start = model.indexOf(
      { ...lane, wordIndex: request.wordIndex },
      "first",
    );
    const end = model.indexOf(
      { ...lane, wordIndex: request.endWordIndex ?? request.wordIndex },
      "last",
    );
    if (start === undefined || end === undefined || end < start) return;
    onFixText({ start, end });
  }, [request, model, onFixText]);

  const renderEditor = (span: ScriptSpan) => {
    const count = span.end - span.start + 1;
    const value = joinWords(texts.slice(span.start, span.end + 1));
    const pin = pinned;
    return (
      <FixTextField
        value={value}
        initialDraft={
          held !== null && held.pin === pin
            ? (held.draft ?? undefined)
            : undefined
        }
        onDraftChange={(draft) => {
          if (held && held.pin === pin) held.draft = draft;
        }}
        label={count === 1 ? "Fix text" : `Fix text, ${count} words`}
        cancelLabel="Cancel fix"
        onDone={(typed, via) =>
          pin ? commit(pin, typed, via) : Promise.resolve(FIX_MOVED)
        }
      />
    );
  };

  return {
    editing: enabled ? editing : null,
    renderEditor,
    onFixText: enabled ? onFixText : undefined,
  };
}
