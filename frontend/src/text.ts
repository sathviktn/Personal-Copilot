/**
 * Small text helpers shared across the UI (#256).
 *
 * Each of these used to be written separately in three to six places with
 * slightly different edge cases (trailing slashes, empty messages). One copy
 * keeps the wording and the edge cases the same everywhere.
 */

/** `noun` for one, `noun` + "s" otherwise (every noun the UI counts is regular). */
export function pluralise(count: number, noun: string): string {
  return count === 1 ? noun : `${noun}s`;
}

/** `1 file` / `8 files`: a count with its noun. */
export function countOf(count: number, noun: string): string {
  return `${count} ${pluralise(count, noun)}`;
}

/**
 * Final segment of a stored path. Accepts back slashes (Windows paths) and
 * ignores trailing slashes, which would otherwise give an empty name.
 */
export function basename(path: string): string {
  const stripped = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = stripped.lastIndexOf("/");
  return idx === -1 ? stripped : stripped.slice(idx + 1);
}

/**
 * Readable text for a failed request or action.
 *
 * `ApiError.message` already carries FastAPI's `detail`; any other `Error`
 * contributes its message; anything else (or an empty message) gets
 * `fallback`, which should say what failed.
 */
export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}
