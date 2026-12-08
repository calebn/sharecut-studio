import { type DeliverFiles, filesOfKinds } from "./deliverFiles";
import { FeedSection } from "./FeedSection";
import { EMPTY_VIEW, type FeedAccess, type SourceOwner } from "./feedLogic";
import type { FeedData } from "./useFeed";

export type FeedBenchProps = {
  data: FeedData;
  access: FeedAccess;
  onOpenSource: (owner: SourceOwner) => void;
  /** The files the export folder holds; the feed file shows in the listing. */
  files?: DeliverFiles;
  filesRunning?: boolean;
  exportBlockedReason?: string;
};

/** The Podcast listing for feed data loaded above it, so the listing outlives a remount of what shows it. */
export function FeedBench({
  data,
  access,
  onOpenSource,
  files,
  filesRunning = false,
  exportBlockedReason,
}: FeedBenchProps) {
  return (
    <FeedSection
      view={data.served?.view ?? EMPTY_VIEW}
      itemXml={data.served?.itemXml ?? ""}
      state={
        data.served ? "ready" : data.load === "error" ? "error" : "loading"
      }
      access={access}
      request={data.request}
      problem={data.problem}
      onAction={data.act}
      exportBlockedReason={exportBlockedReason}
      onRetry={data.refresh}
      onDismissProblem={data.dismissProblem}
      onOpenSource={onOpenSource}
      files={files && filesOfKinds(files, ["feed"], filesRunning)}
    />
  );
}
