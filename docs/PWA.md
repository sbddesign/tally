# Home-screen experience

tally uses the existing standalone manifest and green tally-gate icons. The manifest
has a stable `/` identity and starts at `/`, preserving the normal login and book
selection flow. No credential appears in an install URL or browser storage added
by this feature. The Android maskable mark is inset to fit the central safe circle,
including its round stroke caps; regenerate it with `make icons`.

The first eligible Activity visit shows an optional invitation. **Not now** persists
in that browser's localStorage; storage failures do not stop the app. The guide at
`/install` is public and remains reachable through login and Settings. Installing
from a signed-in browser helps supported browsers carry the login cookie over.
The app uses the existing cookie/passkey authentication and expiry rules.

On browsers that emit `beforeinstallprompt`, the guide's install button consumes
the saved event directly in a click. Cancellation and failure keep manual help
available. Acceptance means installation was requested, not proof it finished;
`appinstalled` or standalone display mode hides install controls. iOS/iPadOS use
the Share menu instructions, with **Open as Web App** when available. No share API
is invoked by tally. Browser menus and supported installation options vary.

Use HTTPS (or localhost for development). Plain HTTP keeps the ordinary web UI and
manual guide, but does not advertise the full install experience or register a
worker. Installed layout retains system status controls, zoom and scrolling;
shell padding accounts for safe-area insets in portrait and landscape.

## Offline boundary

`/service-worker.js` is served as JavaScript with `Cache-Control: no-cache` and must
stay at the origin root. It caches **only** `/static/offline.html`, fetched without
credentials. That page has inline styling and icon geometry, so it does not need
fonts, scripts or images from the network. It contains no financial or user data.

Human-facing GET navigations use the network first. A network failure on a supported
page returns the generic reconnect document at the requested URL; **Try again**
reloads that URL. API calls, HTMX fragments, downloads and POSTs are not intercepted.
HTTP errors are not replaced. There is no offline bookkeeping, write queue, account
snapshot or authentication bypass. Existing browser HTTP caching is unchanged.
The fallback requires a successful earlier worker installation; a first-ever visit
while disconnected still uses the browser's own error page.

The worker does not force activation over open clients. Updates activate after old
clients close, and delete only old `tally-offline-*` caches. Bump the cache version in
`service-worker.js` whenever `offline.html` changes. The static directory is bundled
with the existing server package; there is no frontend build step.

## Verification

Automated checks:

```sh
uv run pytest -q
node --test packages/tally-server/tests/js/*.test.cjs
```

The JavaScript suite covers prompt lifetime, dismissal, blocked storage, standalone
and insecure contexts, cache contents and requests that must bypass the worker.
The server suite covers public asset access, multi-book routing, and authenticated
versus logged-out home-screen launch. The JS suite runs in CI with Node 22.

Browser acceptance path:

1. Sign in with a synthetic household. On a phone, follow Activity's invitation.
   Dismiss it, reload, and confirm it stays dismissed; reopen the guide from Settings.
2. Check iPhone/iPad manual steps, Android help, and desktop help. In eligible Chrome,
   check the real install event/button; private browsing may not offer installation.
3. Inspect phone, narrow phone, landscape and desktop layouts in light/dark themes.
   Confirm keyboard access, wrapping, zoom, and that no install controls show in
   standalone mode. Browser emulation does not prove physical iOS installation.
4. Inspect Cache Storage: only the generic reconnect document belongs to this worker.
   Disconnect or stop the synthetic server and navigate to Activity. Restore access,
   press **Try again**, and confirm the authenticated page returns.
5. On a physical iPhone and Android device, install from your HTTPS/private-network
   address, inspect the icon and system status bar, close/reopen the app, and exercise
   login, book selection and logout. Hardware home-screen installation is a manual
   check; desktop emulation cannot verify the OS confirmation or cookie migration.

References: [Chrome install criteria](https://web.dev/articles/install-criteria),
[install prompt lifecycle](https://web.dev/learn/pwa/installation-prompt),
[Apple's home-screen instructions](https://support.apple.com/guide/iphone/open-as-web-app-iphea86e5236/ios),
[WebKit cookie migration](https://webkit.org/blog/14787/webkit-features-in-safari-17-2/),
[Apple status-bar metadata](https://developer.apple.com/library/archive/documentation/AppleApplications/Reference/SafariHTMLRef/Articles/MetaTags.html).
