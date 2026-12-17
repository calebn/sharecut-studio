import type { FieldKey } from "../../types/feedView";
import { type DeliverFiles, filesOfKinds } from "./deliverFiles";
import { FeedSection } from "./FeedSection";
import { EMPTY_VIEW, type FeedAccess, type OpenSource } from "./feedLogic";
import type { FeedData } from "./useFeed";
import type { GroundedCopyData } from "./useGroundedCopy";

export type FeedBenchProps = {
  data: FeedData;
  access: FeedAccess;
  onOpenSource: OpenSource;
  files?: DeliverFiles;
  filesRunning?: boolean;
  exportBlockedReason?: string;
  focusField?: { key: FieldKey; seq: number } | null;
  onFocusFieldHandled?: () => void;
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
  groundedCopy,
  onPlayAt,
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
      focusField={focusField}
      onFocusFieldHandled={onFocusFieldHandled}
      groundedCopy={groundedCopy}
      onPlayAt={onPlayAt}
    />
  );
}
