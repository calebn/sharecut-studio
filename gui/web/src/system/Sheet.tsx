import {
  type ReactNode,
  type RefObject,
  useEffect,
  useRef,
  useState,
} from "react";
import { BottomSheet, CloseButton, Dialog } from "../ui";
import type { DrawerDetent } from "../ui/BottomSheet";
import { tip } from "../ui/tip";
import type { SystemIconName } from "./icons";
import { SystemIcon } from "./SystemIcon";

type SheetStep = {
  title: string;
  children: ReactNode;
  onBack: () => void;
  backLabel?: string;
};

export type SheetProps = {
  /**
   * `anchored` 320 and `side` 400 are static frames in the page; `centered`
   * wraps Dialog and `bottom` wraps BottomSheet (phone detents). `end` is a
   * modal Dialog docked full height to the end edge, 420 px wide. `takeover`
   * is a full-screen modal Dialog (for 200% text on cramped/phone frames).
   */
  form: "anchored" | "side" | "centered" | "end" | "bottom" | "takeover";
  title: string;
  /** The object icon in the header. Static frames only. */
  icon?: SystemIconName;
  children: ReactNode;
  /** One primary, in the thumb zone. */
  footer?: ReactNode;
  /**
   * A pushed step replaces the body. In the static frames the header shows
   * Back and the step's title. Dialog and BottomSheet own their header, so
   * there the title changes and Back sits at the top of the body.
   */
  step?: SheetStep | null;
  onClose: () => void;
  /** Dialog (centered, end, takeover) and BottomSheet forms only. */
  open?: boolean;
  /**
   * Bottom form: a drawer detent, or `fit`, as tall as its rows (capped at the
   * slot) with no grabber, for a short list such as the Create here menu.
   * Without `onDetentChange` this is the starting height: the sheet resizes
   * itself, starts here again on each open, and ignores a changed prop while
   * open. Pass `onDetentChange` as well to control the height.
   */
  detent?: DrawerDetent | "fit";
  /** Makes the bottom form's detent controlled: the host owns it and `detent` wins. */
  onDetentChange?: (detent: DrawerDetent) => void;
  /** Extra class on the Dialog or BottomSheet panel, for a sheet with its own width. */
  panelClassName?: string;
  shortcuts?: readonly string[];
  /** Centered, end and bottom forms: the control that takes focus on open, instead of Close. Wins over `focusTitleOnOpen`. */
  initialFocusRef?: RefObject<HTMLElement | null>;
  focusTitleOnOpen?: boolean;
  animateDetent?: boolean;
};

function BackButton({
  onBack,
  label = "Back",
}: {
  onBack: () => void;
  label?: string;
}) {
  return (
    <button
      type="button"
      className="sys-icon-btn"
      aria-label={label}
      onClick={onBack}
      {...tip({ text: label, drawnOnly: true })}
    >
      <SystemIcon name="chevron-left" size={16} />
    </button>
  );
}

const FOCUSABLE = "button, input, select, textarea, a[href]";

function Body({
  step,
  backInBody,
  children,
  rowsRef,
}: Pick<SheetProps, "step" | "children"> & {
  backInBody: boolean;
  rowsRef: RefObject<HTMLDivElement | null>;
}) {
  if (!step) {
    return (
      <div ref={rowsRef} className="sys-sheet-rows">
        {children}
      </div>
    );
  }
  return (
    <div ref={rowsRef} className="sys-sheet-rows">
      {backInBody ? (
        <BackButton onBack={step.onBack} label={step.backLabel} />
      ) : null}
      {step.children}
    </div>
  );
}

/** The Sheet frame: header 40, rows, optional footer. No Apply button: rows act as they change. */
export function Sheet({
  form,
  title,
  icon,
  children,
  footer,
  step,
  onClose,
  open = true,
  detent = "half",
  onDetentChange,
  panelClassName,
  initialFocusRef,
  focusTitleOnOpen,
  animateDetent = false,
  shortcuts,
}: SheetProps) {
  const heading = step ? step.title : title;
  const initial: DrawerDetent = detent === "fit" ? "half" : detent;
  const controlled = onDetentChange !== undefined;
  const [own, setOwn] = useState(initial);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setOwn(initial);
  }
  const shown = controlled ? initial : own;
  const headingRef = useRef<HTMLHeadingElement>(null);
  const rowsRef = useRef<HTMLDivElement>(null);
  const hadStep = useRef(false);
  // The bottom form leads its own header with Back, so a step has no body row for it.
  const backInBody =
    form === "centered" || form === "end" || form === "takeover";
  const staticFrame = form === "anchored" || form === "side";
  const pushed = Boolean(step);
  // A push or a back replaces the body, so the focused control unmounts. Move
  // focus to the new step's heading (static frames) or its first control.
  useEffect(() => {
    if (hadStep.current === pushed) return;
    hadStep.current = pushed;
    if (staticFrame) {
      headingRef.current?.focus({ preventScroll: true });
      return;
    }
    // The bottom form's Back lives in the header, ahead of the body's controls.
    // Coming back to the list, focus goes to the row the guest came from.
    const focusFirst = () =>
      (
        rowsRef.current
          ?.closest("[role=dialog]")
          ?.querySelector<HTMLElement>(".bottom-sheet-back") ??
        rowsRef.current?.querySelector<HTMLElement>('[aria-current="true"]') ??
        rowsRef.current?.querySelector<HTMLElement>(FOCUSABLE)
      )?.focus({ preventScroll: true });
    focusFirst();
    // The new title restarts the overlay hook, which moves focus to Close on
    // the next frame. Take it back after that, unless the user moved it.
    const frame = requestAnimationFrame(() => {
      const active = document.activeElement;
      if (
        !active ||
        active === document.body ||
        active.closest(".dialog-close, .bottom-sheet-header")
      ) {
        focusFirst();
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [pushed, staticFrame]);
  const body = (
    <Body step={step} backInBody={backInBody} rowsRef={rowsRef}>
      {children}
    </Body>
  );
  if (form === "centered" || form === "end" || form === "takeover") {
    const frame =
      form === "end"
        ? "sys-sheet-end"
        : form === "takeover"
          ? "sys-sheet-takeover"
          : "sys-sheet-centered";
    return (
      <Dialog
        open={open}
        onClose={onClose}
        title={heading}
        initialFocusRef={initialFocusRef}
        edge={form === "end" ? "end" : undefined}
        panelClassName={panelClassName ? `${frame} ${panelClassName}` : frame}
        footer={footer}
        shortcuts={shortcuts}
      >
        {body}
      </Dialog>
    );
  }
  if (form === "bottom") {
    return (
      <BottomSheet
        open={open}
        onClose={onClose}
        backgroundPolicy="interactive"
        title={heading}
        focusTitleOnOpen={focusTitleOnOpen}
        initialFocusRef={step ? undefined : initialFocusRef}
        back={
          step
            ? {
                label: step.backLabel ?? "Back",
                icon: <SystemIcon name="chevron-left" size={20} />,
                onBack: step.onBack,
              }
            : undefined
        }
        className={panelClassName}
        animateDetent={animateDetent}
        size={detent === "fit" ? "fit" : shown}
        drawer={
          detent === "fit"
            ? undefined
            : {
                detents: ["peek", "half", "full"],
                detent: shown,
                onDetentChange: (next) => {
                  if (!controlled) setOwn(next);
                  onDetentChange?.(next);
                },
                label: "Sheet height",
              }
        }
      >
        <div className="sys-sheet-bottom">
          <div className="sys-sheet-scroll">{body}</div>
          {footer ? <div className="sys-sheet-footer">{footer}</div> : null}
        </div>
      </BottomSheet>
    );
  }
  const Frame = form === "side" ? "aside" : "section";
  return (
    <Frame className={`sys-sheet sys-sheet--${form}`} aria-label={title}>
      <div className="sys-sheet-header">
        {step ? (
          <BackButton onBack={step.onBack} label={step.backLabel} />
        ) : icon ? (
          <SystemIcon name={icon} size={16} />
        ) : null}
        <h2 ref={headingRef} tabIndex={-1} className="sys-sheet-title">
          {heading}
        </h2>
        <CloseButton onClick={onClose} />
      </div>
      <div className="sys-sheet-scroll">{body}</div>
      {footer ? <div className="sys-sheet-footer">{footer}</div> : null}
    </Frame>
  );
}
