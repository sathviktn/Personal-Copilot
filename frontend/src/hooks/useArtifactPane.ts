/**
 * Open/closed state of the right-hand Artifacts pane (#159).
 *
 * An empty pane used to take a quarter of the window on every new chat. The
 * rule now is derived from the chat itself:
 *
 * - **No artifacts → collapsed** to a slim toggle; **some → open.**
 * - The state is re-derived whenever the active conversation or its artifact
 *   count changes, so a finished upload always brings the pane back and
 *   switching to an empty chat collapses it again.
 * - In between, a manual toggle (or the shell opening the pane because an
 *   upload just started) sticks.
 *
 * Re-deriving uses React's "adjust state while rendering" pattern (compare
 * against the last key seen) instead of an effect, so there is no frame
 * where the pane renders in the stale state.
 */
import { useState } from "react";

/** What {@link useArtifactPane} returns. */
export interface ArtifactPaneState {
  /** Whether the full pane (header, upload progress, artifact list) shows. */
  open: boolean;
  /** Open or collapse the pane until the chat or its artifacts change. */
  setOpen: (open: boolean) => void;
}

/**
 * Track whether the Artifacts pane is open for the active conversation.
 *
 * Args:
 *   conversationId: Id of the active conversation.
 *   artifactCount: Number of artifacts recorded on that conversation.
 *
 * Returns:
 *   The current open state and a setter for manual toggles.
 */
export function useArtifactPane(
  conversationId: string,
  artifactCount: number,
): ArtifactPaneState {
  const key = `${conversationId}:${artifactCount}`;
  const [open, setOpen] = useState(artifactCount > 0);
  const [seenKey, setSeenKey] = useState(key);

  if (key !== seenKey) {
    // Conversation switched or artifacts were added/removed: re-derive.
    setSeenKey(key);
    setOpen(artifactCount > 0);
  }

  return { open, setOpen };
}
