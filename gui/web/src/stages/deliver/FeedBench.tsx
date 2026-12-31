import type { FieldKey } from "../../types/feedView";
import { type DeliverFiles, filesOfKinds } from "./deliverFiles";
import { FeedSection } from "./FeedSection";
import { EMPTY_VIEW, type FeedAccess, type OpenSource } from "./feedLogic";
import type { FeedData } from "./useFeed";
import { type GroundedCopyData, useGroundedCopy } from "./useGroundedCopy";

export type FeedBenchProps = {
  data: FeedData;
  access: FeedAccess;
  onOpenSource: OpenSource;
  files?: DeliverFiles;
  filesRunning?: boolean;
  exportBlockedReason?: string;
  focusField?: { key: FieldKey; seq: number } | null;
  onFocusFieldHandled?: () => void;
  projectPath?: string | null;
  groundedCopyRefreshKey?: string;
  groundedCopy?: GroundedCopyData;
  onPlayAt?: (atSec: number) => void;
};

export function FeedBench({
  data,
  access,
  onOpenSource,
  files,
  filesRunning = false,
  exportBlockedReason,
  focusField,
  onFocusFieldHandled,
  projectPath = null,
  groundedCopyRefreshKey,
  groundedCopy,
  onPlayAt,
}: FeedBenchProps) {
  const loadedCopy = useGroundedCopy(
    access === "host" && !groundedCopy ? projectPath : null,
    {
      refreshKey: groundedCopyRefreshKey,
      onFeedServed: data.applyServed,
      onFeedUpdated: data.refresh,
    },
  );
  const activeCopy =
    access === "host"
      ? (groundedCopy ?? (projectPath ? loadedCopy : undefined))
      : undefined;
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
      kept={data.kept}
      onDropKept={data.dropKept}
      onOpenSource={onOpenSource}
      files={files && filesOfKinds(files, ["feed"], filesRunning)}
      focusField={focusField}
      onFocusFieldHandled={onFocusFieldHandled}
      groundedCopy={activeCopy}
      onPlayAt={onPlayAt}
    />
  );
}
