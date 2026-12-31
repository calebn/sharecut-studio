import { useEffect, useRef, useState } from "react";
import { dispatchComposer } from "../../commands/composer";
import { registerComposerFocus } from "../../commands/composerFocus";
import { resolveCommentAnchor } from "../../comments/commentAnchor";
import { commentTimeLabel } from "../../comments/commentTimeLabel";
import { keptLine } from "../../comments/keptLine";
import {
  commentPostedStatus,
  usePostComment,
} from "../../comments/usePostComment";
import { canComment, commentRole, shareTokenFromKey } from "../../shareMode";
import { isComposerSurface } from "../../state/composerSession";
import { useDawStore } from "../../state/dawStore";
import { hostCauseNow } from "../../state/hostReach";
import { useDaw } from "../../state/useDaw";
import type { BodyEdit } from "../../system/Composer";
import { Button, InlineError } from "../../ui";
import { useModalOpen } from "../../ui/useModalOpen";
import {
  capCommentName,
  commitCommentActor,
  GUEST_SESSION_LABEL,
  limitCommentName,
  saveCommentAuthor,
  savedGuestName,
  sessionDisplayName,
} from "../../utils/commentAuthor";
import { formatTimeShort } from "../../utils/time";
import type { CommentFrameAttachment } from "../../video/reviewPicture";
import { ActionItemsField } from "./ActionItemsField";
import { filledActions } from "./actionItems";
import { ComposeAnchor } from "./ComposeAnchor";
import { TrackScope } from "./TrackScope";

// Post continuations can outlive their host and still reach the shared composer.
let lastComposerPostId = 0;

type ComposerOptions = {
  draftPresent: boolean;
  scope: string[];
  actionLines: string[];
};

export type CommentComposerOptions = {
  guest: boolean;
  listen: boolean;
  docked: boolean;
  alwaysOpen: boolean;
  returnFocus: (field: HTMLTextAreaElement | null) => HTMLElement | null;
  keepOnClose?: boolean;
};

export function useCommentComposer({
  guest,
  listen,
  docked,
  alwaysOpen,
  returnFocus,
  keepOnClose = false,
}: CommentComposerOptions) {
  const {
    project,
    projectPath,
    commentDraft,
    body,
    sending,
    guestMode,
    capabilities,
    shell,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    commentDraft: s.commentDraft,
    body: s.composer.draft?.text ?? "",
    sending: s.composer.post !== null,
    guestMode: s.guestMode,
    capabilities: s.shareCapabilities,
    shell: s.shellBreakpoint,
  }));
  const role = commentRole(projectPath, guestMode, guest);
  const mayComment = canComment(projectPath, guestMode, capabilities);
  const showComposer = mayComment && (commentDraft !== null || alwaysOpen);
  const token = guest ? shareTokenFromKey(projectPath) : null;
  const composeRef = useRef<HTMLTextAreaElement>(null);
  const postComment = usePostComment();
  const [name, setName] = useState(() =>
    guest ? savedGuestName() : sessionDisplayName(role),
  );
  // Only a guest names themselves, and a browser that already knows the name
  // has nothing left to ask.
  const [nameKnown, setNameKnown] = useState(
    () => guest && capCommentName(savedGuestName()) !== "",
  );
  const [postedRev, setPostedRev] = useState(0);
  const [posted, setPosted] = useState<{ text: string } | null>(null);
  const [options, setOptions] = useState<ComposerOptions>(() => ({
    draftPresent: commentDraft !== null,
    scope: [],
    actionLines: [],
  }));
  const [attachedFrame, setAttachedFrame] = useState<{
    projectPath: string;
    attachment: CommentFrameAttachment;
  } | null>(null);
  const draftPresent = commentDraft !== null;
  // The next comment starts on all tracks again.
  if (options.draftPresent !== draftPresent) {
    setOptions({
      draftPresent,
      scope: draftPresent ? options.scope : [],
      actionLines: draftPresent ? options.actionLines : [],
    });
    if (!draftPresent && attachedFrame !== null) {
      setAttachedFrame(null);
    }
  }
  const activeAttachedFrame =
    mayComment && attachedFrame?.projectPath === projectPath
      ? attachedFrame.attachment
      : null;
  const { scope, actionLines } = options;
  const tracks = project?.tracks;
  const draftNamesTracks = (commentDraft?.trackIds?.length ?? 0) > 0;
  const scopeTracks =
    !guest && !draftNamesTracks && tracks && tracks.length > 1 ? tracks : null;
  // A person who picked A and then lost A (deleted, or the row hid) posts session-wide, not at a ghost.
  const chosen = scopeTracks
    ? scope.filter((id) => scopeTracks.some((t) => t.id === id))
    : [];

  // Action items are an editor's tool; a guest comment never carries them.
  const mayAct = !guest;

  const modalOpen = useModalOpen();
  const focusedDraftRef = useRef<typeof commentDraft>(null);
  // A new draft, from C or the Edit verb, opens the field with focus.
  useEffect(() => {
    if (!showComposer || !commentDraft) {
      focusedDraftRef.current = null;
      return;
    }
    if (modalOpen || focusedDraftRef.current === commentDraft) return;
    focusedDraftRef.current = commentDraft;
    composeRef.current?.focus();
  }, [showComposer, commentDraft, modalOpen]);
  useEffect(() => {
    if (!showComposer || shell === "phone" || listen) return;
    return registerComposerFocus(() => {
      composeRef.current?.focus();
      return document.activeElement === composeRef.current;
    });
  }, [showComposer, shell, listen]);
  // A link that can no longer comment leaves no draft behind, and plays on what the composer paused.
  useEffect(() => {
    if (!mayComment) dispatchComposer({ type: "reset" });
  }, [mayComment]);

  const open = () => {
    const state = useDawStore.getState();
    if (isComposerSurface(state.composer.surface)) composeRef.current?.focus();
    else {
      const anchor = resolveCommentAnchor(state);
      if (anchor.source === "refreshing") {
        state.announceStatus(anchor.reason, { tone: "error" });
        return;
      }
      dispatchComposer({
        type: "open",
        anchor: anchor.draft,
        replacePin: anchor.source === "selection",
        listen,
      });
    }
  };

  // The field unmounts when the draft clears, so focus goes back to the
  // caller's stage (found before it unmounts) and the keyboard keeps its place.
  const stageOf = () => returnFocus(composeRef.current);

  // A Post that fails after the field was left has nowhere to say so.
  const leaves = useRef(0);
  const leave = (event: "close" | "discard") => {
    const stage = stageOf();
    leaves.current += 1;
    postComment.setError(null);
    dispatchComposer({ type: event });
    stage?.focus({ preventScroll: true });
  };
  const close = () => {
    setOptions((current) => ({ ...current, scope: [], actionLines: [] }));
    setAttachedFrame(null);
    leave("discard");
  };
  /** Listen layout: the typed text and its time wait for the next Comment. */
  const collapse = () => leave("close");

  const attachPictureFrame = (attachment: CommentFrameAttachment) => {
    if (!mayComment) return;
    postComment.setError(null);
    setAttachedFrame({ projectPath, attachment });
    dispatchComposer({
      type: "open",
      anchor: { startSec: attachment.timelineSec, endSec: null },
      replacePin: true,
      listen,
    });
    composeRef.current?.focus();
  };

  // A guest who blanks a saved name posts under it, so show it. The generic
  // "Guest" label stays out of the field: a first post never needs a name.
  const showGuestActor = (who: string) => {
    if (who !== GUEST_SESSION_LABEL) setName(who);
  };

  const post = async () => {
    const { composer: session } = useDawStore.getState();
    if (session.post || !session.draft) return;
    const stage = stageOf();
    const id = ++lastComposerPostId;
    const left = leaves.current;
    dispatchComposer({ type: "postStart", id });
    const result = await postComment.post({
      body: session.draft.text,
      trackIds: chosen,
      actionTexts: mayAct ? filledActions(actionLines) : [],
      author: commitCommentActor(name, role, guest ? showGuestActor : setName),
    });
    if (!result.ok) {
      dispatchComposer({ type: "postFailed", id });
      if (left !== leaves.current) postComment.setError(null);
      return;
    }
    if (guest && capCommentName(name)) {
      saveCommentAuthor(name, role);
      setNameKnown(capCommentName(savedGuestName()) !== "");
    }
    if (guest) {
      setPostedRev((n) => n + 1);
      // A blanked field posted under the saved name: show that name again.
      setName((typed) => (capCommentName(typed) ? typed : savedGuestName()));
    }
    setOptions((current) => ({ ...current, scope: [], actionLines: [] }));
    setAttachedFrame(null);
    const say = useDawStore.getState().announceStatus;
    if (result.kept && token) {
      say(keptLine("Comment", hostCauseNow(token)));
      setPosted({ text: "Comment kept for sending" });
    } else {
      say(commentPostedStatus(result.comment));
      setPosted({
        text: result.comment
          ? `Comment added at ${commentTimeLabel(result.comment)}`
          : "Comment saved for later",
      });
    }
    const active = document.activeElement;
    const keepsFocus =
      !active ||
      active === document.body ||
      !!composeRef.current?.closest(".rv-compose")?.contains(active);
    dispatchComposer({ type: "postDone", id });
    if (keepsFocus) stage?.focus({ preventScroll: true });
  };

  const type = (value: string, edit?: BodyEdit) => {
    const state = useDawStore.getState();
    const anchor = resolveCommentAnchor(state);
    // While the selection's words are refreshing the draft has no pin; the
    // next keystroke that resolves pins it, and Post refuses until then.
    dispatchComposer({
      type: "type",
      text: value,
      composing: edit?.composing ?? false,
      undo: edit?.undo ?? false,
      fresh: anchor.source === "refreshing" ? null : anchor.draft,
    });
  };

  const composer = showComposer ? (
    <div className="rv-compose" data-docked={docked ? "" : undefined}>
      <ComposeAnchor
        compact
        explainEmpty
        onEscape={listen || keepOnClose ? collapse : close}
        onClose={listen || (keepOnClose && docked) ? collapse : undefined}
        body={body}
        onBodyChange={type}
        onSubmit={() => void post()}
        name={
          guest
            ? {
                value: name,
                onChange: (v) => setName(limitCommentName(v)),
                saved: nameKnown,
                postedRev,
              }
            : undefined
        }
        state={sending ? "posting" : "idle"}
        inputRef={composeRef}
      />
      {activeAttachedFrame ? (
        <div className="review-picture-attached">
          <span className="review-picture-attached-label">
            {`Picture frame @ ${formatTimeShort(activeAttachedFrame.timelineSec)}`}
          </span>
          <Button
            variant="link"
            className="review-picture-attached-remove"
            aria-label={`Remove attached picture frame at ${formatTimeShort(activeAttachedFrame.timelineSec)}`}
            onClick={() => {
              setAttachedFrame(null);
              composeRef.current?.focus();
            }}
          >
            Remove
          </Button>
        </div>
      ) : null}
      {scopeTracks ? (
        <TrackScope
          tracks={scopeTracks}
          value={scope}
          onChange={(next) =>
            setOptions((current) => ({ ...current, scope: next }))
          }
          disabled={sending}
        />
      ) : null}
      {mayAct ? (
        <ActionItemsField
          lines={actionLines}
          onChange={(next) =>
            setOptions((current) => ({ ...current, actionLines: next }))
          }
          disabled={sending}
        />
      ) : null}
      <InlineError message={postComment.error} />
    </div>
  ) : undefined;

  return { composer, posted, open, composeRef, collapse, attachPictureFrame };
}
