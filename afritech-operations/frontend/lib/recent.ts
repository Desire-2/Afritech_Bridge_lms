/** Shared "newly added" window for catalogue pickers. */
export const RECENT_DAYS = 7;
const RECENT_MS = RECENT_DAYS * 24 * 60 * 60 * 1000;

/**
 * True when a catalogue row was created within the recent window.
 *
 * Dates come from the API as ISO strings (or null for legacy rows), so an
 * unparseable value is treated as "not new" rather than throwing in a render.
 */
export function isNewlyAdded(value: string | null | undefined): boolean {
  if (!value) return false;
  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) return false;
  return Date.now() - time < RECENT_MS;
}
