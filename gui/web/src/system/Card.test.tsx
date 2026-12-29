import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { Card } from "./Card";

it("calls onDismiss from the button the caller named", async () => {
  const onDismiss = vi.fn();
  render(
    <Card
      title="Get ShareCut ready"
      dismissLabel="Dismiss the setup card"
      onDismiss={onDismiss}
    >
      <p>Body</p>
    </Card>,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Dismiss the setup card" }),
  );
  expect(onDismiss).toHaveBeenCalledOnce();
});
