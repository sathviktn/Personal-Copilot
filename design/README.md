# Design pass, stage 1: critique and directions

Not shipped: the frontend image builds from `frontend/` only. Screenshots of the
current UI (`origin/phase-6`, fake e2e backend) are in `screens/before/`; the three
directions are in `directions/index.html` (open it in a browser) with PNG renders.

## Why it reads as plain

1. **No colour identity.** Every surface, border and control is `neutral-*`; the only hue is
   the green status dot. Primary actions are black in light mode, and in dark mode the primary
   fill matches the sidebar, so "New chat", "Compile wiki" and "Send" read as plain text
   (`02-chat-cited-1280-dark.png`, `04-sources-1280-dark.png`). There is no visible primary action in dark.
2. **Flat type hierarchy.** System UI at 12–16 px everywhere. The chat title, the answer, the
   sidebar items and button labels are within 2 px of each other. Settings section labels are
   tracked-out caps (`06-settings`), the only typographic device in the app.
3. **The core feature looks generic.** A cited answer is the product's whole promise, but the
   answer is a grey bubble and the citations are grey cards whose second line repeats the file
   name; the match badge is low-contrast grey (`02-chat-cited`). Nothing says "this came from your files".
4. **The sidebar outweighs the chat.** The Knowledge base box (three full-width buttons of equal
   weight) is the heaviest object on screen, while the chat area below one answer is empty white.
5. **Local-first is invisible.** The best differentiator (nothing leaves the machine) appears only
   in the first-run paragraph. Afterwards a 8 px green dot is all that remains.
6. **Empty states are forms.** The first-run guide has good content but is a bordered box of rows;
   Indexed files and Sources empty states are a dashed box or one grey line (`05`, `04`).
7. **No motion, mixed radii.** Messages and panels appear instantly; radii vary (`rounded-lg`,
   `xl`, `2xl`, pills) without meaning; native `<select>` for answer mode in the composer.
8. **Admin page** is a single bordered form on a blank page (`11-admin`).

## Directions

See `directions/index.html`. A. Margin (calm editorial), B. Index (crisp technical),
C. Hearth (warm personal). Fonts in the mockup are local stand-ins; the named fonts are all
SIL OFL 1.1; the chosen direction's IBM Plex is self-hosted through `@fontsource` (no CSP change: `font-src 'self'` covers it).

## Chosen: B. Index (2026-12-04, shipped in v0.9.0: #236, #239)

Built in `frontend/src/index.css` (tokens), `frontend/src/components/ui/` (primitives) and every
component. `screens/after/` holds the same shots as `screens/before/`, from the same fake backend.
Only a subset of the screenshots is committed (first run, chat, indexed files, settings, phone chat;
light and dark).
