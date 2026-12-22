import { Button } from "./Button";
import { CoverScreen } from "./CoverScreen";

type Props = {
  /** What went wrong. */
  message: string;
  /** What to do next, when the person looking at the screen can act. */
  hint?: string;
  /** A way to try again, when reloading can help. */
  action?: { label: string; onClick: () => void };
};

export function ErrorScreen({ message, hint, action }: Props) {
  return (
    <CoverScreen shellClassName="error-screen">
      <div className="stack tight" role="alert">
        <p className="home-screen-error">{message}</p>
        {hint && <p className="lede">{hint}</p>}
        {action && <Button onClick={action.onClick}>{action.label}</Button>}
      </div>
    </CoverScreen>
  );
}
