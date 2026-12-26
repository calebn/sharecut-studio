import {
  type FormEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useAfter } from "../hooks/useAfter";
import { initialPointerKind } from "../hooks/usePointerType";
import { Button } from "../ui";
import { Dialog } from "../ui/Dialog";
import { BUSY_REASON } from "../ui/disabledReason";
import { isOff } from "../ui/focusTarget";
import { COMMENT_NAME_MAX } from "../utils/commentAuthor";
import { HeadphonesControl } from "./HeadphonesControl";
import {
  consentDetails,
  consentLine,
  type HeadphonesChoice,
  type HeadphonesRule,
  JOIN_TEXT,
  type JoinBlocker,
  type JoinFocus,
  type JoinLiveLock,
  type JoinMic,
  type JoinMicAction,
  type JoinPrimary,
  type JoinRow,
  type JoinRowAction,
  type JoinStep,
  type JoinTake,
  joinFocus,
  joinGuestModel,
  joinHeadline,
  joinProducerModel,
  lateTakeLine,
  listenersLine,
  liveLockLine,
  mediaServerLine,
  STORAGE_BLOCKED_TEXT,
  storageSeenLine,
} from "./joinSheetModel";
import { MicRow, MicStatus } from "./MicRow";
import { PersonAvatar, type PersonData } from "./Person";
import type { RoomRole } from "./roomViewModel";
import { SheetRow } from "./SheetRow";
import { SKELETON_RETRY_MS } from "./Skeleton";
import { SystemIcon } from "./SystemIcon";

type JoinHere = { person: PersonData; role: RoomRole; given?: string };
type PendingHeadphonesReveal = {
  target: HTMLElement;
  body: HTMLElement;
  scrollTop: number;
};

export type JoinSheetProps = {
  seat: "guest" | "producer";
  /** Who is in the room now, the host included. */
  here: JoinHere[];
  nameNote?: string | null;
  host: string;
  lookingIn: number;
  name: string;
  onNameChange: (name: string) => void;
  /** Guest only. */
  mic?: JoinMic;
  headphones?: HeadphonesChoice;
  headphonesRule?: HeadphonesRule;
  onHeadphonesChange?: (choice: HeadphonesChoice) => void;
  lowStorage?: boolean;
  /** Extra lines under the mic meter, such as "your saved microphone is gone". */
  micNotes?: string[];
  /** Storage that cannot keep a recording; the first reason, before the name. */
  blocker?: JoinBlocker;
  onBlockerAction?: () => void;
  onMicAction?: (action: JoinMicAction) => void;
  /** The input picked in the mic row; `mic.devices` fills the list. */
  onInputChange?: (inputId: string) => void;
  joining?: boolean;
  /** Producer only: this page is looking in and the room has been told, so the sheet says so. */
  seenByRoom?: boolean;
  onJoin: () => void;
  /**
   * A producer's reason the join has not gone through; shown under the line
   * and cleared by the next press.
   */
  notice?: string;
  /** True only when the live room supports camera video (`PODCAST_VIDEO` + room `video` capability). */
  videoCapable?: boolean;
  take?: JoinTake;
  /** The room's live audio and video go through the host's media server (#6557). */
  mediaServer?: boolean;
  /**
   * This page won't hear the room, whose live media is end-to-end encrypted
   * (#6557): its link has no keys, or this browser can't encrypt. A line
   * before Join says so and what to do; joining still records.
   */
  liveLock?: JoinLiveLock | null;
  /** Not now, Escape and Close all decline, also while joining. A press beside the sheet does not. */
  onDecline: () => void;
};

function Consent({
  host,
  listeners,
  blocker,
  videoCapable = false,
  take,
  mediaServer = false,
  liveLine,
}: {
  host: string;
  listeners: string | null;
  blocker?: JoinBlocker;
  videoCapable?: boolean;
  take?: JoinTake;
  mediaServer?: boolean;
  liveLine: string | null;
}) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  if (blocker?.unavailable) {
    const seen = storageSeenLine(blocker.seenBy);
    return (
      <div className="sys-join-consent">
        <p className="sys-join-line">{STORAGE_BLOCKED_TEXT.line}</p>
        {seen ? <p className="sys-join-line">{seen}</p> : null}
      </div>
    );
  }
  return (
    <div className="sys-join-consent">
      <div className="sys-join-lines">
        <div role="status">
          {take ? (
            <p className="sys-join-line">{lateTakeLine(host, take)}</p>
          ) : null}
        </div>
        <p className="sys-join-line">{consentLine(host, videoCapable)}</p>
        {liveLine ? <p className="sys-join-line">{liveLine}</p> : null}
      </div>
      <Button
        variant="link"
        aria-expanded={open}
        aria-controls={open ? detailsId : undefined}
        onClick={() => setOpen((value) => !value)}
      >
        Details
      </Button>
      {open ? (
        <div id={detailsId} className="sys-join-details">
          <p>{consentDetails(host, videoCapable, take)}</p>
          {mediaServer ? <p>{mediaServerLine(host, videoCapable)}</p> : null}
          {listeners ? <p>{listeners}</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function Footer({
  primary,
  primaryRef,
  onJoin,
  onDecline,
  consent,
}: {
  primary: JoinPrimary;
  primaryRef: RefObject<HTMLButtonElement | null>;
  onJoin: () => void;
  onDecline: () => void;
  consent: ReactNode;
}) {
  const reasonId = useId();
  return (
    <div className="sys-join-footer">
      {consent}
      <Button
        ref={primaryRef}
        variant="primary"
        onClick={primary.busy ? undefined : onJoin}
        aria-busy={primary.busy || undefined}
        aria-disabled={primary.busy || undefined}
        tip={primary.busy ? BUSY_REASON : undefined}
        aria-describedby={primary.reason ? reasonId : undefined}
        disabledReason={
          primary.busy ? undefined : (primary.reason ?? undefined)
        }
      >
        {primary.busy ? (
          <SystemIcon name="progress-ring" size={16} progress={0.3} />
        ) : null}
        {primary.label}
      </Button>
      <p id={reasonId} className="sys-join-reason">
        {primary.reason}
      </p>
      <Button variant="link" onClick={onDecline}>
        {JOIN_TEXT.decline}
      </Button>
    </div>
  );
}

function SlowJoinNote() {
  const slow = useAfter(SKELETON_RETRY_MS);
  return slow ? (
    <p className="sys-join-reason">{JOIN_TEXT.producerSlow}</p>
  ) : null;
}

/** The element for a focus target: a row's first enabled control, else the row. */
function focusElement(
  form: HTMLFormElement | null,
  name: HTMLInputElement | null,
  primary: HTMLButtonElement | null,
  focus: JoinFocus,
): HTMLElement | null {
  if (focus.kind === "name-field") return name;
  if (focus.kind === "primary")
    return primary && !isOff(primary) ? primary : null;
  const row = form?.querySelector<HTMLElement>(`[data-step="${focus.step}"]`);
  if (!row || focus.step === "name") return row ?? null;
  return (
    row.querySelector<HTMLElement>(
      "button:not(:disabled, [aria-disabled='true']), input",
    ) ?? row
  );
}

/**
 * The pre-join sheet over a live room, one Dialog at every width: a card from
 * 600 px, a bottom sheet under it (system-record.css decides). Rows check
 * themselves off as the caller's state moves; the primary stays disabled and
 * names the first row still to do. Presentational: the caller owns the name,
 * the mic and the join itself. Not now, Escape and Close all decline, also while
 * joining; a press beside the sheet does not.
 */
export function JoinSheet({
  seat,
  here,
  host,
  lookingIn,
  name,
  onNameChange,
  mic = { status: "idle" },
  headphones = "unset",
  headphonesRule = "required",
  onHeadphonesChange,
  lowStorage = false,
  micNotes,
  blocker,
  onBlockerAction,
  onMicAction,
  onInputChange,
  joining = false,
  seenByRoom = false,
  notice,
  videoCapable = false,
  take,
  mediaServer = false,
  liveLock = null,
  onJoin,
  onDecline,
  nameNote,
}: JoinSheetProps) {
  const producerLineId = useId();
  const producerSeenId = useId();
  const producerLiveId = useId();
  const [seenPhase, setSeenPhase] = useState<"waiting" | "speaking" | "done">(
    seenByRoom ? "done" : "waiting",
  );
  if (seenByRoom && seenPhase === "waiting") {
    setSeenPhase("speaking");
  } else if (!seenByRoom && seenPhase === "speaking") {
    setSeenPhase("done");
  }
  const nameRef = useRef<HTMLInputElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const primaryRef = useRef<HTMLButtonElement>(null);
  const [pointer] = useState(initialPointerKind);
  const guest = seat === "guest";
  const liveLine = liveLock ? liveLockLine(liveLock, seat) : null;
  const guestModel = joinGuestModel({
    name,
    mic,
    headphones,
    headphonesRule,
    lowStorage,
    micNotes,
    blocker,
    joining,
  });
  const producerModel = joinProducerModel({ name, joining });
  const { next, ready, primary } = guest ? guestModel : producerModel;

  const pendingHeadphonesReveal = useRef<PendingHeadphonesReveal | null>(null);
  const hasMicInputs = mic.status === "ready" && Boolean(mic.devices?.length);
  const micNoteCount = guestModel.micNotes.length;
  useLayoutEffect(() => {
    const pending = pendingHeadphonesReveal.current;
    if (!pending || (next === "headphones" && !hasMicInputs)) return;
    const { target, body, scrollTop } = pending;
    // A warning that left again shortens the rows, which clamps the scroll.
    const max = Math.max(0, body.scrollHeight - body.clientHeight);
    if (
      next !== "headphones" ||
      target !== document.activeElement ||
      body.scrollTop !== Math.min(scrollTop, max) ||
      getComputedStyle(body).overflowY !== "auto"
    ) {
      pendingHeadphonesReveal.current = null;
      return;
    }

    const style = getComputedStyle(target);
    const ringOutset = Math.max(
      0,
      (Number.parseFloat(style.outlineWidth) || 0) +
        (Number.parseFloat(style.outlineOffset) || 0),
    );
    const bottom =
      body.getBoundingClientRect().bottom -
      (Number.parseFloat(getComputedStyle(body).borderBottomWidth) || 0);
    const hidden = target.getBoundingClientRect().bottom + ringOutset - bottom;
    if (hidden > 0) body.scrollTop += Math.ceil(hidden);
    pending.scrollTop = body.scrollTop;
  }, [hasMicInputs, next, micNoteCount]);

  const nextRef = useRef(next);
  const liveNextRef = useRef(next);
  useLayoutEffect(() => {
    liveNextRef.current = next;
  });
  // Focus the guest already put in the form stays: typing can begin before the
  // sheet's first frame places focus.
  const initialFocusRef = useMemo(
    () => ({
      get current() {
        const active = document.activeElement;
        if (
          active instanceof HTMLElement &&
          formRef.current?.contains(active) &&
          !active.matches(".sys-join-row")
        ) {
          return active;
        }
        return focusElement(
          formRef.current,
          nameRef.current,
          primaryRef.current,
          joinFocus(liveNextRef.current, pointer),
        );
      },
    }),
    [pointer],
  );

  useLayoutEffect(() => {
    initialFocusRef.current?.focus();
  }, [initialFocusRef]);

  // A row the sheet parked focus on (a wait, such as the browser's prompt or
  // the storage check) hands it on when the row resolves, and so does a control
  // the guest pressed that then leaves the sheet (an action that resolves, a
  // retry that starts), even when the step is unchanged: both drop focus to
  // the page. Focus the guest chose, including a control they blurred on
  // purpose, stays put.
  const lastFocused = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const inSheet = (node: unknown): node is HTMLElement =>
      node instanceof HTMLElement &&
      !!formRef.current?.closest(".sys-join-dialog")?.contains(node);
    const track = (event: FocusEvent) => {
      if (inSheet(event.target)) lastFocused.current = event.target;
    };
    if (inSheet(document.activeElement)) {
      lastFocused.current = document.activeElement;
    }
    const form = formRef.current;
    const clearPendingReveal = () => {
      pendingHeadphonesReveal.current = null;
    };
    form?.addEventListener("focusout", clearPendingReveal);
    document.addEventListener("focusin", track);
    return () => {
      form?.removeEventListener("focusout", clearPendingReveal);
      document.removeEventListener("focusin", track);
    };
  }, []);
  useEffect(() => {
    const previous = nextRef.current;
    const nextChanged = previous !== next;
    nextRef.current = next;
    const last = lastFocused.current;
    const left = !!last && !last.isConnected;
    if (left) lastFocused.current = null;
    const active = document.activeElement;
    const parked =
      active instanceof HTMLElement && active.matches(".sys-join-row");
    const dropped = !active || active === document.body;
    if (!((nextChanged && (parked || dropped)) || (left && dropped))) return;
    const target = focusElement(
      formRef.current,
      nameRef.current,
      primaryRef.current,
      joinFocus(next, pointer),
    );
    target?.focus();
    if (
      previous === "mic" &&
      next === "headphones" &&
      pointer === "fine" &&
      mic.status === "ready" &&
      !hasMicInputs &&
      target &&
      target === document.activeElement
    ) {
      const body = target.closest<HTMLElement>(".command-palette-body");
      if (body && getComputedStyle(body).overflowY === "auto") {
        pendingHeadphonesReveal.current = {
          target,
          body,
          scrollTop: body.scrollTop,
        };
      }
    }
  });

  // "fine": Enter means a keyboard is in use, so the name field is the right target.
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (joining) return;
    if (ready) {
      onJoin();
      return;
    }
    focusElement(
      formRef.current,
      nameRef.current,
      primaryRef.current,
      joinFocus(next, "fine"),
    )?.focus();
  };

  const rowOf = (key: JoinStep) =>
    guestModel.rows.find((row) => row.key === key) as JoinRow;
  const act = (kind: JoinRowAction["kind"]) =>
    kind === "blocker" ? onBlockerAction?.() : onMicAction?.(kind);
  const nameField = (
    <input
      ref={nameRef}
      type="text"
      className="sys-join-input"
      aria-label="Your name"
      autoComplete="name"
      autoCapitalize="words"
      autoCorrect="off"
      spellCheck={false}
      maxLength={COMMENT_NAME_MAX}
      enterKeyHint={ready ? "go" : "next"}
      value={name}
      onChange={(event) => onNameChange(event.target.value)}
    />
  );

  const nameStatus = (
    <p className="sys-join-name-note" aria-live="polite">
      {nameNote}
    </p>
  );

  return (
    <Dialog
      open
      title={joinHeadline(here)}
      panelClassName="sys-join-dialog"
      initialFocusRef={initialFocusRef}
      scrimDismisses={false}
      descriptionId={
        guest
          ? undefined
          : [
              producerLineId,
              seenByRoom ? producerSeenId : null,
              liveLine ? producerLiveId : null,
            ]
              .filter(Boolean)
              .join(" ")
      }
      onClose={onDecline}
      footer={
        <Footer
          primary={primary}
          primaryRef={primaryRef}
          onJoin={onJoin}
          onDecline={onDecline}
          consent={
            guest ? (
              <Consent
                host={host}
                listeners={listenersLine(here, lookingIn)}
                blocker={blocker}
                videoCapable={videoCapable}
                take={take}
                mediaServer={mediaServer}
                liveLine={liveLine}
              />
            ) : liveLine ? (
              <div className="sys-join-consent">
                <p id={producerLiveId} className="sys-join-line">
                  {liveLine}
                </p>
              </div>
            ) : null
          }
        />
      }
    >
      <form
        ref={formRef}
        className="sys-join"
        data-seat={seat}
        onSubmit={submit}
      >
        {here.length > 0 ? (
          <div className="sys-join-here" aria-hidden="true">
            {here.map((entry) => (
              <PersonAvatar
                key={`${entry.person.name}-${entry.person.colorIndex}`}
                person={entry.person}
                size={32}
              />
            ))}
          </div>
        ) : null}
        {guest ? (
          <>
            {blocker ? (
              <SheetRow row={rowOf("storage")} onAction={act} />
            ) : null}
            <SheetRow row={rowOf("name")}>
              {nameField}
              {nameStatus}
            </SheetRow>
            <SheetRow row={rowOf("mic")} onAction={act}>
              <MicRow
                mic={mic}
                notes={guestModel.micNotes}
                onInputChange={onInputChange}
              />
              <MicStatus row={rowOf("mic")} />
            </SheetRow>
            <SheetRow row={rowOf("headphones")}>
              <HeadphonesControl
                rule={headphonesRule}
                choice={headphones}
                note={guestModel.headphonesNote}
                onChange={onHeadphonesChange}
              />
            </SheetRow>
          </>
        ) : (
          <>
            <SheetRow row={producerModel.row}>{nameField}</SheetRow>
            <p id={producerLineId} className="sys-join-line sys-join-listen">
              <SystemIcon name="headphones" size={24} />
              {JOIN_TEXT.producerLine}
            </p>
            {seenByRoom ? (
              <p
                id={producerSeenId}
                className="sys-join-line sys-join-listen sys-join-seen"
              >
                <SystemIcon name="eye" size={24} />
                {JOIN_TEXT.producerSeen}
              </p>
            ) : null}
            <p className="sr-only" aria-live="polite">
              {seenByRoom && seenPhase !== "done" ? JOIN_TEXT.producerSeen : ""}
            </p>
            {nameStatus}
            {notice ? (
              <p role="alert" className="sys-join-reason">
                {notice}
              </p>
            ) : null}
            <div className="sys-join-slow-status" role="status">
              {joining ? <SlowJoinNote /> : null}
            </div>
          </>
        )}
      </form>
    </Dialog>
  );
}
