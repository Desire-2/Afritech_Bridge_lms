/**
 * Shared helpers for turning unknown API error payloads into display-safe
 * values.
 *
 * Backends return several error shapes:
 *   { message, error_type, details }                  (legacy auth routes)
 *   { success: false, error: { code, message, details } } (AAGE / v1 AI routes)
 *   { error: { code, message, details } }              (v2 integration API)
 *   { detail: "..." } | { detail: { msg: "..." } }      (FastAPI)
 *
 * The important invariant is that `message` is ALWAYS a string. Returning the
 * nested error object (for example `{ code, details, message }`) makes React
 * throw error #31 ("Objects are not valid as a React child") the moment a
 * component renders it.
 */

/** Text that never helps a user and must not be shown as a message. */
const UNUSABLE_MESSAGES = new Set(['[object object]', 'undefined', 'null']);

function usableString(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  if (UNUSABLE_MESSAGES.has(trimmed.toLowerCase())) return undefined;
  return trimmed;
}

/**
 * Extract a human-readable string from any common API error payload.
 * Returns `undefined` when no usable string exists, so callers can supply
 * their own fallback instead of rendering an object.
 */
export function extractErrorMessage(value: unknown): string | undefined {
  const direct = usableString(value);
  if (direct) return direct;

  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const record = value as Record<string, unknown>;

  // Try the common envelope fields in priority order. `error` and `message`
  // may themselves be objects, hence the recursion.
  return (
    extractErrorMessage(record.message) ??
    extractErrorMessage(record.error) ??
    extractErrorMessage(record.detail) ??
    extractErrorMessage(record.msg) ??
    extractErrorMessage(record.reason)
  );
}

/**
 * Extract structured details from an envelope, including the nested
 * `{ error: { details } }` shape used by the AAGE API.
 */
export function extractErrorDetails(value: unknown): unknown {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const record = value as Record<string, unknown>;

  if (record.details !== undefined && record.details !== null) return record.details;

  const nested = record.error;
  if (nested && typeof nested === 'object' && !Array.isArray(nested)) {
    const inner = nested as Record<string, unknown>;
    if (inner.details !== undefined && inner.details !== null) return inner.details;
  }

  const detail = record.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    return detail;
  }

  return undefined;
}

/**
 * Extract a machine-readable error code from any common API error payload.
 * `error_type` is kept as a fallback for legacy routes.
 */
export function extractErrorCode(value: unknown): string | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const record = value as Record<string, unknown>;

  const direct = usableString(record.code) ?? usableString(record.error_type);
  if (direct) return direct;

  const nested = record.error;
  if (nested && typeof nested === 'object' && !Array.isArray(nested)) {
    const inner = nested as Record<string, unknown>;
    return usableString(inner.code) ?? usableString(inner.error_type);
  }

  return undefined;
}

/**
 * Best-effort display message for a caught value. Never returns an object.
 */
export function errorMessage(value: unknown, fallback: string): string {
  if (value instanceof Error) {
    const direct = usableString(value.message);
    if (direct) return direct;
  }
  return extractErrorMessage(value) ?? fallback;
}
