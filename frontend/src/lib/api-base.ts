/**
 * API base URL used by both the browser and server code.
 *
 * In production the browser talks to the frontend origin and `next.config.ts`
 * rewrites `/api/v1/*` to the real backend. This means the browser only has to
 * resolve the site's own domain. Some ISPs, captive portals and corporate DNS
 * filters cannot resolve `*.onrender.com`, which surfaced as
 * `net::ERR_NAME_NOT_RESOLVED` and looked like "no internet" even though the
 * page itself had loaded fine.
 *
 * On the server there is no origin to resolve a relative path against, so we
 * use the configured absolute URL (`API_URL` first, then the public variable).
 * In development the browser keeps using the configured absolute URL.
 */
const PUBLIC_API_URL = (process.env.NEXT_PUBLIC_API_URL || '').replace(/\/+$/, '');
const SERVER_API_URL = (
  process.env.API_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  ''
).replace(/\/+$/, '');

const IS_PRODUCTION = process.env.NODE_ENV === 'production';
const SAME_ORIGIN_API_PATH = '/api/v1';
const LOCAL_API_URL = 'http://localhost:5001/api/v1';

export const API_BASE_URL = (() => {
  if (typeof window === 'undefined') {
    // Server-side rendering, route handlers and server components.
    return SERVER_API_URL || LOCAL_API_URL;
  }

  if (IS_PRODUCTION) {
    return SAME_ORIGIN_API_PATH;
  }

  return PUBLIC_API_URL || LOCAL_API_URL;
})();
