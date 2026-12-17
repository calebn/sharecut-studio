import {
  type DeliverStageProps as BodyProps,
  DeliverStage as DeliverStageBody,
} from "../../stages/deliver/DeliverStage";
import type { FeedBenchProps } from "../../stages/deliver/FeedBench";
import { useFeed } from "../../stages/deliver/useFeed";
import type { Fix } from "../../types/feedView";

type Props = Omit<BodyProps, "feed"> & {
  projectPath: string | null;
  bodyKey: string;
  feed: Omit<FeedBenchProps, "data" | "access"> & {
    refreshKey?: string;
    onCommand?: (fix: Fix) => void;
  };
};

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
      feed={
        projectPath
          ? {
              data,
              access: "host",
              projectPath,
              groundedCopyRefreshKey: refreshKey,
              onPlayAt: body.onPlayFrom,
              ...bench,
            }
          : undefined
      }
    />
  );
}
