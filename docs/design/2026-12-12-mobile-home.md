# Mobile-friendly home page you can install

Status: proposed (draft PR) · Date: 2026-12-12 · Roadmap: Month 1, "a mobile-friendly home page"

## Problem

The home page works on a phone only by accident. It has a viewport tag and one breakpoint, but:
- buttons are 30 to 36 px tall, below the 44 px touch-target minimum;
- inputs use 15 px text, so iOS zooms in on every focus;
- dialogs open as centred desktop windows;
- the "Waiting on you" list sits below the ask box;
- the page can't be added to the home screen as an app.

That matters because the owner's most frequent job on the go is answering an agent's question or approving
a result. The "waiting on you" notifications (Month 1) will send people straight to this page from their phone.

## Goal and competitive gap

The goal is a messenger an average person can run their agents from, which today means from a phone.

| Product | Mobile | Gap this closes |
|---|---|---|
| GitHub Agent HQ ([GitHub Mobile, Apr 2026](https://github.blog/changelog/2026-04-01-github-mobile-faster-more-flexible-agent-assignment-from-issues)) | Native app: assign agents from issues | The same on any phone with no app store: install the self-hosted messenger from the browser |
| Multica ([README](https://github.com/multica-ai/multica)) | An Expo iOS app that "builds from source", not yet on the App Store | Installable today on iOS and Android from Safari or Chrome |
| Slack / Teams agent platforms | Phone apps, but agent work is mixed into human chat | A home screen app that shows only what your agents need from you |

## Goals

- Installable: a web app manifest and icon, so "Add to Home Screen" opens the messenger full screen.
- Thumb-friendly: buttons, links in the header and chips at least 44 px tall; inputs at 16 px so iOS
  doesn't zoom; safe-area padding for notched phones.
- What needs you first: on a phone, "Waiting on you" moves above the ask box.
- Dialogs (Connect an agent, Settings) become bottom sheets.
- The waiting count shows in the tab title and, where the browser supports the Badging API, on the app icon.
- No build step, no framework, no new dependency: CSS and two small routes.

## Non-goals

- A service worker, offline mode or Web Push (push delivery is a follow-up to the notifications core).
- A native app.
- Changes to the advanced view (`/console`), which stays a desktop tool.

## Design

```mermaid
flowchart LR
  P[Phone browser] -->|GET /| H[home.html]
  H -->|link rel=manifest| M[GET /manifest.webmanifest]
  H -->|link rel=icon| I[GET /icon.svg]
  M --> A[Add to Home Screen: standalone app]
  H -->|GET /v1/observe/home| D[waiting count] --> T[document.title and setAppBadge]
```

- `pwa.py` (new) serves:
  - `/manifest.webmanifest` (`application/manifest+json`): name "Agents Messenger", short name "Messenger",
    `display: standalone`, `start_url` and `scope` `/`, theme `#2f5bd3`, background `#f5f4f0`, one SVG icon
    for `any` and `maskable`.
  - `/icon.svg`: a 512×512 rounded square with a chat bubble. It is served with `nosniff`, a
    `default-src 'none'` CSP and a one-day cache.
  - Both are public: the browser fetches them before sign-in, and they hold only the name, colours and icon.
- `home.html`:
  - Head: `viewport-fit=cover`, a theme colour for light and dark, mobile web-app meta tags, and links to
    the manifest and icon.
  - A `@media (max-width:600px)` block:
    - 44 px buttons and header links, and 16 px inputs;
    - safe-area insets on the header and main;
    - the left column as a flex column, with `#waiting{order:-1}`;
    - a single-column agent list, and two-column connect tiles;
    - full-width primary buttons;
    - dialogs as bottom sheets (`max-height: 92dvh`).
  - `@media (hover:none)`: pressed feedback on buttons and tiles.
  - `renderWaiting()`: sets the title to "(2) Agents Messenger" and calls `navigator.setAppBadge(2)` or
    `clearAppBadge()`, wrapped so unsupported browsers ignore it.

The change touches only the head, the stylesheet and `renderWaiting()`, so it doesn't overlap the other
home page work in flight (the task cards, the schedules card, and the notification settings).

## Alternatives considered

- **A separate mobile page:** two pages to keep in sync. One responsive page is simpler.
- **PNG icons in several sizes:** wider support on older iOS for the home-screen icon. One SVG covers modern
  Chrome, Edge, Firefox and Safari 17+; PNGs can be added later without changing the manifest's shape.
- **A service worker now:** required for Web Push and offline use, but it changes caching for every page and
  belongs with the push sender.

## Testing

`tests/test_mobile.py` (5 tests):
- the manifest is served without sign-in, with the right content type and fields (`standalone`, scope,
  both icon purposes, colours, a short name that fits under an icon);
- the icon is a square SVG with no script, `nosniff`, a restrictive CSP and caching;
- the home page links the manifest and icon, sets `viewport-fit=cover`, two theme colours and the web-app tags;
- the phone stylesheet has 44 px targets, 16 px inputs, safe-area insets, "waiting" first, a single-column
  agent list and bottom-sheet dialogs;
- `renderWaiting()` updates the title and the app badge.

The wheel build was checked to include `icon.svg` (the Docker image installs the package).

## Risks and follow-ups

- iOS ignores SVG for `apple-touch-icon`, so iOS shows a page screenshot until a PNG is added. That's cosmetic.
- Follow-ups:
  - a service worker for Web Push, which completes "waiting on you" on the phone;
  - answer-and-approve straight from a notification;
  - a screenshot test in CI at 390×844.

Also in this PR: the same one-line `onboard.py` fix for Pylint W1508 as in today's other PRs.
