import { useEffect, useId, useRef } from "react";
import type { ShareOptions } from "../../../stages/deliver/shareLogic";
import { TunnelStatusLine } from "../../../stages/deliver/TunnelStatusLine";
import { TUNNEL_UNREADABLE_COPY } from "../../../stages/deliver/tunnelStatusCopy";
import type { InviteGroup } from "../../../types/stage";
import { InlineError } from "../../../ui";
import { innermostModalPanel } from "../../../ui/modalGate";
import { ListenLinkRow } from "./ListenLinkRow";
import { RecordLinks } from "./RecordLinks";
import { ReviewLinks } from "./ReviewLinks";

type Props = {
  options: ShareOptions;
  /** The group to bring into view and focus on open: the Record links, from the empty Person tile. */
  at?: InviteGroup | null;
};

/**
 * The Invite sheet's rows: Review links, Record links, Listen link. Rows act as
 * they change; there is no Apply and no Create button, the link is made on its
 * first Copy.
 */
export function InviteBody({ options, at = null }: Props) {
  const {
    error,
    status,
    recovery,
    tunnel,
    tunnelUnreadable,
    blockedKey,
    rows,
  } = options;
  const reviewId = useId();
  const recordId = useId();
  const listenId = useId();
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const recordHeading = useRef<HTMLHeadingElement>(null);
  const listenHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (!at) return;
    const target = {
      review: reviewHeading,
      record: recordHeading,
      listen: listenHeading,
    }[at];
    // The dialog moves focus to its first control on the next frame; land after it.
    let inner = 0;
    const outer = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => {
        target.current?.focus({ preventScroll: true });
        target.current?.scrollIntoView?.({ block: "start" });
      });
    });
    return () => {
      cancelAnimationFrame(outer);
      cancelAnimationFrame(inner);
    };
  }, [at]);

  // A copy the browser refused leaves the link selected, ready for Mod+C.
  useEffect(() => {
    if (!blockedKey) return;
    const text = document.querySelector<HTMLElement>(
      ".sys-link-text[data-selected]",
    );
    const selection = window.getSelection?.();
    if (text && selection) selection.selectAllChildren(text);
  }, [blockedKey, rows]);

  const headings = {
    review: reviewHeading,
    record: recordHeading,
    listen: listenHeading,
  };
  // Undo can outlive this sheet. A reopened Invite owns the same group's
  // action only while it is the innermost modal.
  const returnTo = (group: InviteGroup) => () =>
    headings[group].current ??
    innermostModalPanel()?.querySelector<HTMLElement>(
      `[data-invite-undo-origin="${group}"]`,
    ) ??
    null;
  const stopLink = (group: "review" | "listen") => (token: string) => {
    options.onStop(token, returnTo(group));
  };
  const endRoom = (sessionId: string) => {
    options.onEndRoom(sessionId, returnTo("record"));
  };
  return (
    <div className="inv-body">
      {tunnel ? <TunnelStatusLine status={tunnel} /> : null}
      {!tunnel && tunnelUnreadable ? (
        <div className="share-tunnel" data-tone="neutral">
          <p className="share-tunnel-headline" role="status">
            <span className="share-tunnel-dot" aria-hidden="true" />
            {TUNNEL_UNREADABLE_COPY}
          </p>
        </div>
      ) : null}
      <div className="inv-feedback" aria-live="polite">
        {recovery.kind === "needs_refresh" ? (
          <>
            <p role="alert" className="inv-note">
              {recovery.message}
            </p>
            {recovery.refreshError ? (
              <p className="inv-note">
                Refresh failed: {recovery.refreshError}
              </p>
            ) : null}
          </>
        ) : null}
        {error ? <InlineError message={error} /> : null}
        {!error && recovery.kind === "refreshing" ? (
          <p className="inv-note">Refreshing mix preview…</p>
        ) : null}
        {!error && recovery.kind === "retrying" ? (
          <p className="inv-note">Mix refreshed. Making the link…</p>
        ) : null}
        {status && !error && recovery.kind === "idle" ? (
          <p className="inv-note">{status}</p>
        ) : null}
      </div>
      <section className="inv-group" data-group="review">
        <h3
          ref={reviewHeading}
          id={reviewId}
          className="inv-heading"
          data-invite-undo-origin="review"
          tabIndex={-1}
        >
          Review links
        </h3>
        <p className="inv-note">
          People who open a review link can comment, or edit if you let them.
          Links don't expire. Stop sharing turns one off, and Undo brings it
          back for a few seconds.
        </p>
        <ReviewLinks
          labelledBy={reviewId}
          options={options}
          onStop={stopLink("review")}
        />
      </section>
      <section className="inv-group" data-group="record">
        <h3
          ref={recordHeading}
          id={recordId}
          className="inv-heading"
          data-invite-undo-origin="record"
          tabIndex={-1}
        >
          Record links
        </h3>
        <p className="inv-note">
          A guest link records the person who joins. A producer link lets your
          producer listen and comment without being recorded. Record links don't
          expire. End room in the Record stage header turns them off. An earlier
          room that is not the Record stage's can be ended here; Undo brings it
          back for a few seconds.
        </p>
        <RecordLinks
          labelledBy={recordId}
          options={options}
          onEndRoom={endRoom}
        />
      </section>
      <section className="inv-group" data-group="listen">
        <h3
          ref={listenHeading}
          id={listenId}
          className="inv-heading"
          data-invite-undo-origin="listen"
          tabIndex={-1}
        >
          Listen link
        </h3>
        <p className="inv-note">
          For the finished episode: listeners hear the version current when you
          first copy the link.
        </p>
        <ListenLinkRow options={options} onStop={stopLink("listen")} />
      </section>
    </div>
  );
}
