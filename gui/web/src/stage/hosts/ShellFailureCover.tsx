import { type RefObject, useRef } from "react";
import { shellFailureCover } from "../../shellLoadFailure";
import { Cover } from "../../system/Cover";
import {
  RETRY_ACTION,
  TRYING_LABEL,
  useCoverPress,
} from "../../system/useCoverPress";
import type { LoadFailure } from "./hostModels";
import { useDamagedFile } from "./useDamagedFile";

const ALL_PROJECTS = "All projects";

/**
 * The studio's first read of the episode failed: one fixed sentence for the
 * kind of failure, and the buttons that help for it. A press on Try again is
 * answered on the button and in a status line, and the sentence stays put.
 */
export function ShellFailureCover({
  title,
  failure,
  scope,
}: {
  /** The region's own title, for a failure with no cause title of its own. */
  title: string;
  failure: Extract<LoadFailure, { source: "shell" }>;
  scope: RefObject<HTMLDivElement | null>;
}) {
  const cover = shellFailureCover(failure.cause, {
    stageTitle: title,
    name: failure.name,
  });
  const history = useDamagedFile(
    failure.cause.audience === "host" && failure.cause.kind === "damaged",
    failure.name,
    failure.onRetry,
  );
  const titleRef = useRef<HTMLHeadingElement>(null);
  const { busy, status, press } = useCoverPress({
    scope,
    title: titleRef,
    key: cover.key,
    trying: failure.trying ?? false,
    stillFailing: cover.stillFailing,
    changed: cover.changed,
  });
  const retry = cover.retry
    ? {
        label: cover.retry,
        onClick: () => {
          press();
          failure.onRetry();
        },
        busy,
        busyLabel: TRYING_LABEL,
        actionId: RETRY_ACTION,
      }
    : undefined;
  const home =
    cover.home && failure.onHome
      ? { label: ALL_PROJECTS, onClick: failure.onHome }
      : undefined;
  const restore = history
    ? {
        label: "Restore from History",
        onClick: history.restore,
        busy: history.restoring,
        busyLabel: "Restoring…",
      }
    : undefined;
  const [primary, secondary] = (
    restore
      ? [restore, home]
      : cover.lead === "home"
        ? [home, retry]
        : [retry, home]
  ).filter((action) => action !== undefined);
  return (
    <div role="alert" ref={scope}>
      <Cover
        size="region"
        glyph={cover.glyph}
        title={cover.title}
        titleRef={titleRef}
        primary={primary}
        secondary={secondary}
        status={history ? history.failed : retry ? status : undefined}
      >
        {history ? history.sentence : cover.sentence}
      </Cover>
    </div>
  );
}
