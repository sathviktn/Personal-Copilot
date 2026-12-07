/**
 * The one OAuth popup flow, shared by Gmail and Google Drive (#256).
 *
 * Load-bearing decisions:
 *   - **Open synchronously, navigate later.** The tab must open inside the
 *     click handler or popup blockers stop it, but the authorization URL comes
 *     from an awaited request. So a blank tab opens first (before any `await`)
 *     and is pointed at the URL once it arrives.
 *   - **No `noopener` feature string.** With `"noopener"` the spec makes
 *     `window.open` return `null`, which is indistinguishable from a blocked
 *     popup; the old Drive flow reported "popup blocked" every time. Instead
 *     the opener link is cut by hand (`popup.opener = null`) before the tab
 *     leaves `about:blank`, which keeps the same protection: the Google page
 *     can never reach back into this app.
 *   - **Errors are thrown, not shown.** Each caller owns its own error state
 *     and wording; `PopupBlockedError` lets it tell "blocked" apart from a
 *     failed request.
 */

/** Thrown when the browser really refuses to open the tab. */
export class PopupBlockedError extends Error {
  constructor() {
    super("Popup blocker blocked the connection window.");
    this.name = "PopupBlockedError";
  }
}

/**
 * Open an OAuth tab and send it to the URL that `authUrl` resolves to.
 *
 * Call it directly from a click handler, before any other `await`: the tab
 * opens on the first line, while the browser still counts the user gesture.
 *
 * Args:
 *   authUrl: Fetches the provider's authorization URL from the backend.
 *
 * Throws:
 *   PopupBlockedError: when `window.open` returns null.
 *   Whatever `authUrl` throws, after closing the blank tab.
 */
export async function openAuthWindow(authUrl: () => Promise<string>): Promise<void> {
  const popup = window.open("about:blank", "_blank");
  if (!popup) throw new PopupBlockedError();
  // Cut the back-reference now, while the tab is still on about:blank.
  popup.opener = null;
  try {
    popup.location.href = await authUrl();
  } catch (err) {
    popup.close();
    throw err;
  }
}
