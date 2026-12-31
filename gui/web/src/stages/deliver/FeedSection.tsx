import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useDawStore } from "../../state/dawStore";
import { Cover } from "../../system/Cover";
import { Skeleton } from "../../system/Skeleton";
import { StatusGlyph } from "../../system/StatusGlyph";
import { StatusRow } from "../../system/StatusRow";
import { SystemIcon } from "../../system/SystemIcon";
import { iconOf } from "../../system/verbDisplay";
import type {
  FeedEdit,
  FeedView,
  FieldKey,
  Fix,
  WriteRequest,
} from "../../types/feedView";
import { Button, Menu, MenuItem, Toast, type ToastState } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import { toastCopy } from "../../utils/toastCatalog";
import { DeliverSection } from "./DeliverSection";
import type { FileListProps } from "./deliverFiles";
import { ExportedFiles } from "./ExportedFiles";
import { FeedAsk } from "./FeedAsk";
import { FeedBlockers, WRITE_FOCUS_KEY } from "./FeedBlockers";
import { FeedChecks } from "./FeedChecks";
import { FeedKeptText } from "./FeedKeptText";
import { FeedListing } from "./FeedListing";
import type { EditControls, OnEdit } from "./FeedValue";
import {
  canEditFeed,
  checksSummary,
  type FeedAccess,
  FILE_LINE_STATE,
  feedBlockers,
  findingSourceArgs,
  fixBlock,
  fixLabel,
  fixShownInPlace,
  isFeedReadOnly,
  isHostFeed,
  KEY,
  needsInput,
  type OpenSource,
  openFindingSource,
  PIN_FIELDS,
  READ_ONLY_WHY,
  readiness,
  readinessTitle,
  readinessTone,
  writeLine,
  xmlLines,
} from "./feedLogic";
import { GroundedCopyTray } from "./GroundedCopyTray";
import { ShowHostNote, ShowSetup } from "./ShowSetup";
import type { KeptText } from "./useFeed";
import type { GroundedCopyData } from "./useGroundedCopy";
import { useNeedsFocus } from "./useNeedsFocus";

type Props = {
  view: FeedView;
  /** The item as the feed file will carry it. */
  itemXml: string;
  state?: "ready" | "loading" | "error";
  /** Who is looking. A link that is not the host's leaves the show and its files to the host, and a Viewer or Commenter link only reads. */
  access?: FeedAccess;
  /** The last thing that went wrong, in plain words. With `state` error it is why the listing did not load. */
  problem?: string | null;
  onRetry?: () => void;
  onDismissProblem?: () => void;
  kept?: readonly KeptText[];
  onDropKept?: (key: FieldKey) => void;
  /** A write this surface has sent and not heard back from, or one that failed. The service's own file state is none, current or stale. */
  request?: WriteRequest;
  /** Every edit and command the section can start, in the vocabulary the CLI and MCP share. */
  onAction: (fix: Fix) => void;
  exportBlockedReason?: string;
  /** Opens the stage that owns a fact the listing reads but never edits. */
  onOpenSource: OpenSource;
  /** The feed file's row, when the export folder holds one. */
  files?: FileListProps;
  focusField?: { key: FieldKey; seq: number } | null;
  onFocusFieldHandled?: () => void;
  /** Host-only grounded show-note and approved-clip copy proposals (#4459). */
  groundedCopy?: GroundedCopyData;
  /** Play/audition from a timeline timestamp in seconds. */
  onPlayAt?: (atSec: number) => void;
};

type Pane = "listing" | "xml";

const editFix = (edit: FeedEdit): Fix => ({ kind: "edit", edit });

/**
 * The episode as a podcast app will show it, with the feed file behind it.
 * Values are read first; a click edits one in place.
 */
export function FeedSection({
  view,
  itemXml,
  state = "ready",
  access = "host",
  problem,
  onRetry,
  onDismissProblem,
  kept = [],
  onDropKept,
  request,
  onAction,
  exportBlockedReason,
  onOpenSource,
  files,
  focusField = null,
  onFocusFieldHandled,
  groundedCopy,
  onPlayAt,
}: Props) {
  const [pane, setPane] = useState<Pane>("listing");
  const [moreOpen, setMoreOpen] = useState(false);
  const [checksOpen, setChecksOpen] = useState(false);
  const [editing, setEditing] = useState<FieldKey | null>(null);
  const [asking, setAsking] = useState<FieldKey | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [undo, setUndo] = useState<(() => void) | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const file = writeLine(view, request);
  const reason = useDisabledReasonNote(file.blockedReason);
  const refocus = useRef<string | null>(null);
  const reviewFromXml = useRef(false);
  const back = useRef<HTMLElement | null>(null);
  const seenFocusFieldSeq = useRef(0);
  useLayoutEffect(() => {
    const el = root.current;
    if (!el || !focusField || focusField.seq <= 0) return;
    if (focusField.seq === seenFocusFieldSeq.current || state !== "ready") {
      return;
    }
    if (pane !== "listing") {
      setPane("listing");
      return;
    }
    const target =
      el.querySelector<HTMLElement>(
        `[data-field="${focusField.key}"] .fd-value`,
      ) ?? el.querySelector<HTMLElement>(".fd-notes .fd-value");
    seenFocusFieldSeq.current = focusField.seq;
    onFocusFieldHandled?.();
    if (target) {
      target.focus();
      target.scrollIntoView?.({ block: "nearest" });
    }
  }, [focusField, onFocusFieldHandled, pane, state]);
  useLayoutEffect(() => {
    const el = root.current;
    if (!el) return;
    back.current = el.querySelector<HTMLElement>(".fd-notes .fd-value");
    if (pane === "listing" && reviewFromXml.current) {
      reviewFromXml.current = false;
      el.querySelector<HTMLElement>("[data-drift] button")?.focus();
      return;
    }
    const want = refocus.current;
    if (want === null) return;
    const target =
      want === "undo"
        ? [...el.querySelectorAll<HTMLElement>(".ui-toast button")].find(
            (button) => button.textContent === "Undo",
          )
        : el.querySelector<HTMLElement>(`[data-field="${want}"] .fd-value`);
    if (!target) return;
    refocus.current = null;
    target.focus();
  });
  const onFocusNeed = useNeedsFocus(root);
  const blockers = feedBlockers(view, access);
  const needCount = blockers.length;
  const canWrite = file.action !== null && canEditFeed(access);
  const hadNeeds = useRef(needCount);
  useEffect(() => {
    if (state !== "ready") return;
    const was = hadNeeds.current;
    hadNeeds.current = needCount;
    if (was > 0 && needCount === 0 && canWrite)
      useDawStore
        .getState()
        .announceStatus("Ready to write the feed file.", { toast: false });
  }, [needCount, state, canWrite]);
  useEffect(() => {
    if (state !== "error") return;
    useDawStore
      .getState()
      .announceStatus(
        `Could not load the listing. ${problem ?? "Something went wrong. Try again."}`,
        { toast: false, tone: "error" },
      );
  }, [state, problem]);
  const wasRequest = useRef(request);
  useEffect(() => {
    const was = wasRequest.current;
    wasRequest.current = request;
    if (was !== "writing" || request !== undefined || view.file !== "current")
      return;
    const message = "Wrote the feed file.";
    setToast({ id: Date.now(), message });
    setUndo(null);
    useDawStore.getState().announceStatus(message, { toast: false });
  }, [request, view.file]);
  if (state === "error") {
    return (
      <DeliverSection title="Podcast listing">
        <Cover
          size="region"
          glyph="octagon-alert"
          title="Could not load the listing"
          secondary={
            onRetry ? { label: "Try again", onClick: onRetry } : undefined
          }
        >
          {problem ?? "Something went wrong. Try again."}
        </Cover>
      </DeliverSection>
    );
  }
  if (state === "loading") {
    return (
      <DeliverSection title="Podcast listing">
        <div className="fd-loading">
          <p className="fd-loading-text" role="status">
            Loading the listing
          </p>
          <Skeleton layout="list" rows={4} blankMs={0} />
        </div>
      </DeliverSection>
    );
  }
  const notify = (message: string, onUndo?: () => void) => {
    setToast({ id: Date.now(), message });
    setUndo(
      onUndo
        ? () => () => {
            onUndo();
            setToast(null);
          }
        : null,
    );
    useDawStore.getState().announceStatus(message, { toast: false });
  };
  const onEdit: OnEdit = (change, undoWith) => {
    const fromDrift = editing === null;
    onAction(editFix(change));
    if (fromDrift) refocus.current = undoWith ? "undo" : change.key;
    if (undoWith)
      notify(undoWith.message, () => {
        onAction(
          undoWith.by
            ? { kind: "edit", edit: undoWith.edit, by: undoWith.by }
            : editFix(undoWith.edit),
        );
        refocus.current = undoWith.edit.key;
      });
  };
  const edit: EditControls = {
    active: editing,
    begin: setEditing,
    end: () => setEditing(null),
    locked: isFeedReadOnly(access),
  };
  const focusIn = (selector: string) =>
    root.current?.querySelector<HTMLElement>(selector)?.focus();
  const reviewNotes = () => {
    if (pane === "listing") {
      focusIn("[data-drift] button");
      return;
    }
    refocus.current = null;
    reviewFromXml.current = true;
    setEditing(null);
    setPane("listing");
  };
  const blockOf = (fix: Fix) =>
    fixBlock(access, fix) ??
    (fix.kind === "command" && fix.command === "export_episode"
      ? (exportBlockedReason ?? null)
      : null);
  const runFix = (fix: Fix) => {
    if (blockOf(fix)) return;
    const key = needsInput(fix);
    if (key !== null) {
      if (PIN_FIELDS[key]) {
        refocus.current = null;
        setPane("listing");
        setEditing(key);
      } else setAsking(key);
    } else onAction(fix);
  };
  const copy = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      notify(`Copied ${what}`);
    } catch {
      useDawStore
        .getState()
        .announceStatus(toastCopy("deliver.copyFailed", what), {
          tone: "error",
        });
    }
  };
  const ready = readiness(view);
  const tone = readinessTone(ready);
  const first = ready.kind === "ready" ? null : ready.first;
  const firstFix = first?.fix ?? null;
  const firstSource = first ? findingSourceArgs(first) : null;
  const action = isFeedReadOnly(access)
    ? undefined
    : ready.kind === "check"
      ? // Only the notes show Keep mine and Use new in place; other values have nowhere to review.
        ready.first.key === KEY.notes
        ? { label: "Review", onAction: reviewNotes }
        : undefined
      : firstFix
        ? !fixBlock(access, firstFix) && !fixShownInPlace(firstFix, view)
          ? {
              label: fixLabel(firstFix),
              onAction: () => runFix(firstFix),
              disabledReason: blockOf(firstFix) ?? undefined,
            }
          : undefined
        : firstSource
          ? {
              label: "Edit chapters",
              name: `Edit chapters, ${first?.message ?? ""}`,
              onAction: () => openFindingSource(onOpenSource, firstSource),
            }
          : undefined;
  const hasFindings = view.findings.length > 0;
  return (
    <DeliverSection
      title="Podcast listing"
      action={
        <Menu
          open={moreOpen}
          onOpenChange={setMoreOpen}
          label="More for Show notes and feed"
          trigger={(props) => (
            <Button
              {...props}
              aria-label="More for Show notes and feed"
              tip="More"
            >
              <SystemIcon name={iconOf("more")} size={16} />
            </Button>
          )}
        >
          {hasFindings ? (
            <MenuItem
              onSelect={() => {
                setMoreOpen(false);
                setChecksOpen((was) => !was);
              }}
            >
              {checksOpen ? "Hide checks" : `Checks (${checksSummary(view)})`}
            </MenuItem>
          ) : null}
          <MenuItem
            onSelect={() => {
              setMoreOpen(false);
              setPane((was) => (was === "xml" ? "listing" : "xml"));
            }}
          >
            {pane === "xml" ? "Listing" : "XML"}
          </MenuItem>
        </Menu>
      }
    >
      <div className="fd" ref={root}>
        <div className="fd-strip" data-tone={tone}>
          <StatusRow
            state={ready.kind === "ready" ? "done" : "needs-you"}
            title={readinessTitle(ready)}
            detail={first?.message}
            action={action}
          />
        </div>
        <FeedBlockers
          blockers={blockers}
          onFix={runFix}
          blockOf={blockOf}
          readOnly={isFeedReadOnly(access)}
          onFocusNeed={onFocusNeed}
        />
        {isHostFeed(access) ? null : (
          <p className="fd-access">
            {canEditFeed(access)
              ? "You can edit this listing. The show and the hosting template stay with the host."
              : READ_ONLY_WHY}
          </p>
        )}
        {problem ? (
          <div className="fd-problem" role="alert">
            <StatusRow
              density="alert"
              state="failed"
              title="That did not go through"
              detail={problem}
              action={
                onDismissProblem
                  ? { label: "Dismiss", onAction: onDismissProblem }
                  : undefined
              }
            />
          </div>
        ) : null}
        {onDropKept
          ? kept.map((one) => (
              <FeedKeptText
                key={one.key}
                kept={one}
                onAction={onAction}
                onDrop={onDropKept}
              />
            ))
          : null}
        {view.show.kind === "ready" ? null : isHostFeed(access) ? (
          <ShowSetup show={view.show} onAction={onAction} />
        ) : (
          <ShowHostNote show={view.show} />
        )}
        {asking === null ? null : (
          <FeedAsk
            field={asking}
            access={access}
            onSave={(change) => {
              onAction(editFix(change));
              setAsking(null);
            }}
            onCancel={() => setAsking(null)}
          />
        )}
        {isHostFeed(access) && groundedCopy ? (
          <GroundedCopyTray
            copy={groundedCopy}
            onPlayAt={onPlayAt}
            onCopyText={(text, what) => void copy(text, what)}
          />
        ) : null}
        {pane === "listing" ? (
          <FeedListing
            view={view}
            edit={edit}
            onEdit={onEdit}
            onOpenSource={onOpenSource}
            acceptedNotes={
              isHostFeed(access) &&
              Array.isArray(groundedCopy?.data?.show_notes)
                ? groundedCopy.data.show_notes.filter(
                    (n) => n.status === "accepted" && !n.removed,
                  )
                : []
            }
          />
        ) : (
          <pre
            className="fd-xml"
            role="region"
            // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the block scrolls sideways, so it needs a keyboard stop
            tabIndex={0}
            aria-label="Item XML"
          >
            <code>
              {xmlLines(itemXml).map((line) => (
                <span key={line.id} className="fd-xml-line">
                  {line.segments.map((segment) => (
                    <span
                      key={segment.id}
                      className={segment.tag ? "fd-xml-tag" : undefined}
                    >
                      {segment.text}
                    </span>
                  ))}
                </span>
              ))}
            </code>
          </pre>
        )}
        {checksOpen && hasFindings ? (
          <FeedChecks
            defaultOpen
            findings={view.findings}
            summary={checksSummary(view)}
            onFix={runFix}
            blockOf={blockOf}
            readOnly={isFeedReadOnly(access)}
            inPlace={(fix) => fixShownInPlace(fix, view)}
            onOpenSource={onOpenSource}
            onToggle={setChecksOpen}
          />
        ) : null}
        <div className="fd-foot">
          <p className="fd-file-status">
            <StatusGlyph state={FILE_LINE_STATE[request ?? view.file]} colon />
            {file.status}
            {file.writing ? (
              <span className="fd-writing" aria-hidden="true" />
            ) : null}
          </p>
          <div className="fd-actions">
            <Button onClick={() => void copy(view.notesHtml, "notes")}>
              Copy show notes
            </Button>
            <Button
              disabledReason={file.blockedReason}
              {...reason.describedBy}
              onClick={() => void copy(itemXml, "feed item")}
            >
              Copy feed item
            </Button>
            {canWrite ? (
              <Button
                disabledReason={file.blockedReason}
                {...reason.describedBy}
                data-focus-key={WRITE_FOCUS_KEY}
                onClick={() =>
                  onAction({ kind: "command", command: "write_feed" })
                }
              >
                {file.action}
              </Button>
            ) : null}
          </div>
          {reason.note}
        </div>
        {files ? <ExportedFiles {...files} /> : null}
        <Toast
          className="sys-toast-dock"
          toast={toast}
          onUndo={undo ?? undefined}
          returnFocusRef={back}
          onDismiss={() => setToast(null)}
        />
      </div>
    </DeliverSection>
  );
}
