import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, waitFor, within } from "storybook/test";
import type { GuestLoadFailure } from "../../guestLoadFailure";
import { largeText } from "../../storybook/largeText";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { GuestPageCover, NotServedCover } from "./StatusCovers";

/** A review-link cover whose button runs a pretend attempt that fails again after 300 ms. */
function ReviewLinkCover({ failure }: { failure: GuestLoadFailure }) {
  const [trying, setTrying] = useState(false);
  return (
    <GuestPageCover
      failure={failure}
      trying={trying}
      onRetry={() => {
        setTrying(true);
        window.setTimeout(() => setTrying(false), 300);
      }}
    />
  );
}

const meta: Meta<typeof NotServedCover> = {
  title: "Stages/Frame/StatusCover",
  component: NotServedCover,
  tags: ["autodocs"],
  args: {
    notServed: {
      name: "Maya",
      openHref: "/?project=%2Fep%2Fepisode.sharecut",
      homeHref: "/?home=1",
    },
    requestedName: "Rosa and Maya",
    onNavigate: fn(),
  },
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The Status cover for the ways a page has nothing to open: a bad or revoked review link, a review link that did not load (the host\'s computer is asleep or busy, this device has no connection, the link is busy, restricted, unavailable, needing a sign-in, behind a network sign-in page, or failing), and a link to a project this server does not serve (it names the episode the link is for and the one this computer is open on, never a path, and puts focus on Open). A press on the button is answered on the button ("Trying…") and in a status line that says whether it is still failing. Buttons are 36 px (primary, 40 on a page cover) and 32 px with a mouse, 48 px primary on a phone. A 32 px symbol, a 48 px glyph for the case (broken link, moon, cloud with a slash, folder), a 20/24 title, one sentence, one primary button and at most one text button. The server answers the not-served case with the app (HTTP 403), never its own page.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof NotServedCover>;

export const BadLink: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "bad-link" }}
      trying={false}
      onRetry={fn()}
    />
  ),
};

const LONG_TEXT = "A long thought about the second act. ".repeat(140);

export const BadLinkWithUnsentComment: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "bad-link" }}
      trying={false}
      onRetry={fn()}
      unsent={[{ label: "Your comment", text: "Cut the pause at 1:05." }]}
    />
  ),
};

export const BadLinkWithUnsentRtlComment: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "bad-link" }}
      trying={false}
      onRetry={fn()}
      unsent={[{ label: "Your comment", text: "לחתוך את ההפסקה בדקה 1:05" }]}
    />
  ),
};

export const BadLinkWithSeveralUnsentTexts: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "bad-link" }}
      trying={false}
      onRetry={fn()}
      unsent={[
        { label: "Your comment", text: "Cut the pause at 1:05." },
        { label: "Your reply", text: "Agreed, trim it." },
        { label: "Your note", text: "Please keep the laugh." },
      ]}
    />
  ),
};

export const BadLinkWithVeryLongUnsentText: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "bad-link" }}
      trying={false}
      onRetry={fn()}
      unsent={[{ label: "Your comment", text: LONG_TEXT }]}
    />
  ),
};

export const HostAsleepLargeText: Story = {
  beforeEach: largeText,
  render: () => <ReviewLinkCover failure={{ kind: "unreachable" }} />,
};

export const YouAreOfflineLargeText: Story = {
  beforeEach: largeText,
  render: () => <ReviewLinkCover failure={{ kind: "offline" }} />,
};

export const HostAsleepBrowserKeepsNoCopy: Story = {
  render: () => (
    <GuestPageCover
      failure={{ kind: "unreachable" }}
      trying={false}
      onRetry={fn()}
      note="Your browser isn't letting this page keep a saved copy. The page still works while the host answers. If the host stops, what you write here is lost when you close the page."
    />
  ),
};

export const HostAsleep: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "unreachable" }} />,
};

export const HostAsleepPressed: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "unreachable" }} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Try now" }));
    await waitFor(() => canvas.getByText("Still asleep."));
  },
};

export const YouAreOffline: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "offline" }} />,
};

export const YouAreOfflinePressed: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "offline" }} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Try now" }));
    await waitFor(() => canvas.getByText("Still offline."));
  },
};

export const HostBusy: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "busy" }} />,
};

export const LinkBusy: Story = {
  render: () => (
    <ReviewLinkCover failure={{ kind: "rate-limited", retryAfterSec: 30 }} />
  ),
};

export const LinkRestricted: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "restricted" }} />,
};

export const SignInRequired: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "sign-in" }} />,
};

export const LinkUnavailable: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "unavailable" }} />,
};

export const NetworkInTheWay: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "intercepted" }} />,
};

export const ServerFailure: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "server" }} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    await waitFor(() => canvas.getByText("Still not loading."));
  },
};

export const NoReviewRoutes: Story = {
  render: () => <ReviewLinkCover failure={{ kind: "no-review-routes" }} />,
};

export const NotServed: Story = {};

export const NotServedSameName: Story = {
  args: { requestedName: "maya" },
};

const LONG_NAME = "Rosa".repeat(20);

export const NotServedLongName: Story = {
  args: {
    notServed: {
      name: LONG_NAME,
      openHref: "/?project=%2Fep%2Fepisode.sharecut",
      homeHref: "/?home=1",
    },
    requestedName: "Maya".repeat(20),
  },
  beforeEach: largeText,
  globals: { viewport: { value: "phone", isRotated: false } },
};

export const Phone: Story = {
  globals: { viewport: { value: "phone", isRotated: false } },
};
