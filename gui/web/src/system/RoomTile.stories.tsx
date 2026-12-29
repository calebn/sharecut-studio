import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactElement } from "react";
import { fn } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { ListenerAvatar, ListenerRow, RoomTile } from "./RoomTile";

const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const JOSS = { name: "Joss", colorIndex: 2 };
const JON = { name: "Jon", colorIndex: 3 };

const LIVE = { presence: "live", person: MAYA } as const;

const meta: Meta<typeof RoomTile> = {
  title: "Stages/Record/PersonTile",
  component: RoomTile,
  tags: ["autodocs"],
  decorators: [
    (Story) => (
      <div
        style={{
          padding: "var(--space-5)",
          maxInlineSize: "22.5rem",
        }}
      >
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The live-room form of the person tile: 4:3, an avatar whose ring is the live level (3 px at silence, 8 px at peak, set from a 0 to 1 `level`), the name bottom-left, a 16 px glyph cluster bottom-right (muted, signal, ear for listeners) and a neutral Record glyph top-left on the host's tile, and badges top-right (clip count, alert triangle). Every state is also in words or the tile's accessible name; the level is never announced. Presentational: state in, nothing out except Invite.\n\n**Motion.** Animations come later. The ring follows `level` as given, with no easing, no speaking pulse and no clip tick.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RoomTile>;

export const PlaceholderInvite: Story = {
  args: { presence: "placeholder", onInvite: fn() },
};

export const Joining: Story = {
  args: { presence: "joining", person: ANNEKE },
};

export const Live: Story = {
  args: { ...LIVE, level: 0.3 },
};

const onPress = fn();

export const OwnTile: Story = {
  args: {
    ...LIVE,
    person: JON,
    you: true,
    isMe: true,
    onPress,
    level: 0.3,
  },
};

export const Speaking: Story = {
  args: { ...LIVE, level: 0.8, speaking: true },
};

export const Muted: Story = {
  args: { ...LIVE, muted: true, level: 0.6 },
};

export const NotWearingHeadphones: Story = {
  args: { ...LIVE, notWearingHeadphones: true },
};

/** The host's view of a guest whose link is out of date (#6557). */
export const StaleLink: Story = {
  args: { ...LIVE, staleLink: true },
};

/** The host's view of a guest whose browser can't encrypt the room's live audio (#6557). */
export const CantHearBrowser: Story = {
  args: { ...LIVE, cantHear: "unsupported" },
};

/** The host's view of a guest whose link has no keys (#6557). */
export const CantHearLink: Story = {
  args: { ...LIVE, cantHear: "no-link-keys" },
};

/** The host's view of a guest whose browser refused to encrypt a track once in the room (#6557). */
export const CantHearEncrypt: Story = {
  args: { ...LIVE, cantHear: "encrypt-failed" },
};

export const Clipping: Story = {
  args: {
    ...LIVE,
    person: JON,
    level: 1,
    speaking: true,
    clipped: 3,
    alert: true,
  },
};

export const Weak: Story = {
  args: { ...LIVE, person: ANNEKE, level: 0.2, connection: "weak" },
};

export const Lost: Story = {
  args: { ...LIVE, person: JOSS, connection: "lost" },
};

export const Saving: Story = {
  args: { ...LIVE, saving: { done: 64, total: 100 } },
};

export const Saved: Story = {
  args: { ...LIVE, saving: "saved" },
};

export const Failed: Story = {
  args: { ...LIVE, saving: "failed" },
};

export const Declined: Story = {
  args: { presence: "declined", person: JOSS },
};

export const Left: Story = {
  args: { presence: "left", person: JON },
};

export const Self: Story = {
  args: { ...LIVE, level: 0.5, isMe: true },
};

export const Host: Story = {
  args: { ...LIVE, host: true, level: 0.4, isMe: true },
};

export const HostSpeaking: Story = {
  args: { ...LIVE, host: true, level: 0.8, speaking: true },
};

export const HostLeft: Story = {
  args: { presence: "left", person: MAYA, host: true },
};

export const ListenerRowStory: Story = {
  name: "ListenerRow",
  render: () => (
    <ListenerRow>
      <ListenerAvatar person={MAYA} label="You" />
      <ListenerAvatar person={JON} />
    </ListenerRow>
  ),
};

const tileWidth = (rem: number) => (Story: () => ReactElement) => (
  <div style={{ inlineSize: `${rem}rem` }}>
    <Story />
  </div>
);

export const ClippedNarrow: Story = {
  args: { ...LIVE, person: JON, clipped: 1 },
  decorators: [tileWidth(6.25)],
  parameters: {
    docs: {
      description: {
        story:
          'A tile narrower than 9rem (the four-up landscape row) shows only the numeral on its badge; the word is in the DOM and hidden by a container query. The tile\'s name still says "clipped 1 time".',
      },
    },
  },
};

export const ClippedWide: Story = {
  args: { ...LIVE, person: JON, clipped: 3 },
  decorators: [tileWidth(11.25)],
  parameters: {
    docs: {
      description: {
        story:
          'A tile at least 9rem wide reads "Clipped 3" on its badge, and its name says "clipped 3 times".',
      },
    },
  },
};

const FOUR = (
  <div className="sys-room-grid">
    <RoomTile presence="live" person={MAYA} host isMe level={0.5} speaking />
    <RoomTile presence="live" person={ANNEKE} level={0.2} connection="weak" />
    <RoomTile presence="live" person={JOSS} muted clipped={2} />
    <RoomTile presence="joining" person={JON} />
  </div>
);

const STATUS_ROW = (
  <div className="sys-room-grid">
    <RoomTile
      presence="live"
      person={MAYA}
      isMe
      saving={{ done: 3, total: 4 }}
    />
    <RoomTile presence="live" person={JOSS} connection="lost" />
    <RoomTile presence="live" person={ANNEKE} isMe saving="failed" />
    <RoomTile presence="live" person={JON} isMe connection="lost" />
  </div>
);

export const FourPeopleGrid: Story = {
  render: () => FOUR,
};

export const PhoneWidth: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
  // The default decorator caps the width at 22.5rem, which would hide the 390 container.
  decorators: [],
  render: () => (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr)",
        gap: "var(--space-5)",
      }}
    >
      {[360, 390].map((width) => (
        <div
          key={width}
          style={{
            inlineSize: `${width / 16}rem`,
            maxInlineSize: "100%",
            paddingInline: "var(--space-5)",
            boxSizing: "border-box",
          }}
        >
          {FOUR}
          {STATUS_ROW}
        </div>
      ))}
    </div>
  ),
};
