import { type ReactNode, type Ref, useContext, useId } from "react";
import {
  type BenchHeading,
  DeliverBenchFooter,
  DeliverBenchHeading,
  NESTED_HEADING,
} from "./deliverBenchHeading";
import { DeliverBenchStatus } from "./deliverBenchStatus";

type Props = {
  title: string;
  action?: ReactNode;
  children: ReactNode;
  headingRef?: Ref<HTMLHeadingElement>;
};

function assign(
  ref: Ref<HTMLHeadingElement> | undefined,
  el: HTMLHeadingElement | null,
) {
  if (typeof ref === "function") ref(el);
  else if (ref) ref.current = el;
}

function headingRefOf(
  bench: BenchHeading | null,
  own?: Ref<HTMLHeadingElement>,
) {
  const benchRef = bench?.ref;
  if (!benchRef) return own;
  if (!own) return benchRef;
  return (el: HTMLHeadingElement | null) => {
    assign(benchRef, el);
    assign(own, el);
  };
}

export function DeliverSection({ title, action, children, headingRef }: Props) {
  const id = useId();
  const bench = useContext(DeliverBenchHeading);
  const benchFooter = useContext(DeliverBenchFooter);
  const benchStatus = useContext(DeliverBenchStatus);
  const ref = headingRefOf(bench, headingRef);
  const Heading = bench?.level === 3 ? "h3" : "h2";
  const topLevelBench = bench !== null && bench !== NESTED_HEADING;
  return (
    <section className="dv-section" aria-labelledby={id}>
      <header className="dv-section-head">
        <Heading
          ref={ref}
          id={id}
          className="dv-section-title"
          tabIndex={ref ? -1 : undefined}
        >
          {bench?.title ?? title}
        </Heading>
        {action}
      </header>
      {topLevelBench && benchStatus ? (
        <p className="dv-bench-status dv-note">{benchStatus}</p>
      ) : null}
      {bench ? (
        <DeliverBenchHeading.Provider value={NESTED_HEADING}>
          {children}
        </DeliverBenchHeading.Provider>
      ) : (
        children
      )}
      {topLevelBench ? benchFooter : null}
    </section>
  );
}
