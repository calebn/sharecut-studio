import { type ReactNode, useEffect, useRef } from "react";
import { Cover, type CoverProps } from "../system/Cover";

export type GuestCoverRecoveryNotice = {
  heading: string;
  detail: string;
};

/**
 * Owns `<main>`; the Cover is its one section. `status` says how the last
 * save or recovery went, in a polite status line under the Cover's text.
 * Focus moves to the Cover's heading whenever its title changes, the first
 * one included, so a keyboard or screen reader user lands on the new message.
 * The sentence under it is read out when it changes in place.
 */
export function GuestCovers({
  cover,
  status,
  recoveryNotice,
  onOnline,
  onlineMissed,
  videoCopies,
}: {
  cover: CoverProps;
  status?: string | null;
  /** Persistent recovery notice shown on ended links with unsent local audio. */
  recoveryNotice?: GuestCoverRecoveryNotice | null;
  /** Called once when the browser reports it is back online. Absent: no listener. */
  onOnline?: () => void;
  /** True when the browser came back online while the last attempt was still running. */
  onlineMissed?: () => boolean;
  videoCopies?: ReactNode;
}) {
  const titleRef = useRef<HTMLHeadingElement>(null);
  const { title } = cover;
  useEffect(() => {
    titleRef.current?.focus();
  }, [title]);
  useEffect(() => {
    if (!onOnline) {
      return;
    }
    if (navigator.onLine !== false && onlineMissed?.()) {
      onOnline();
      return;
    }
    window.addEventListener("online", onOnline, { once: true });
    return () => window.removeEventListener("online", onOnline);
  }, [onOnline, onlineMissed]);
  const extra =
    recoveryNotice || status || videoCopies ? (
      <>
        {recoveryNotice ? (
          <div className="sys-cover-recovery">
            <h2 className="sys-cover-recovery-title">
              {recoveryNotice.heading}
            </h2>
            <p className="sys-cover-recovery-text">{recoveryNotice.detail}</p>
          </div>
        ) : null}
        {status ? (
          <p className="sys-cover-text" role="status">
            {status}
          </p>
        ) : null}
        {videoCopies}
      </>
    ) : undefined;
  return (
    <main>
      <Cover
        {...cover}
        headingLevel="h1"
        titleRef={titleRef}
        extra={extra}
        sentenceLive
      />
    </main>
  );
}
