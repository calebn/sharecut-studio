import {
  type DeliverStageProps as BodyProps,
  DeliverStage as DeliverStageBody,
} from "../../stages/deliver/DeliverStage";
import type { FeedBenchProps } from "../../stages/deliver/FeedBench";
import { useFeed } from "../../stages/deliver/useFeed";
import type { Fix } from "../../types/feedView";

type Props = Omit<BodyProps, "feed"> & {
  projectPath: string | null;
  /** Remounts the body on a new draft page; the feed above it stays. */
  bodyKey: string;
  feed: Omit<FeedBenchProps, "data" | "access"> & {
    refreshKey?: string;
    onCommand?: (fix: Fix) => void;
  };
};

/**
 * The host's Podcast listing, read once per project above the Deliver body,
 * so a body remount keeps it. Mount it keyed by the project path: a new path
 * needs a new feed hook.
 */
export function DeliverFeedScope({
  projectPath,
  bodyKey,
  feed: { refreshKey, onCommand, ...bench },
  ...body
}: Props) {
  const data = useFeed(projectPath, { access: "host", refreshKey, onCommand });
  return (
    <DeliverStageBody
      key={bodyKey}
      {...body}
      projectPath={projectPath}
      feed={projectPath ? { data, access: "host", ...bench } : undefined}
    />
  );
}
