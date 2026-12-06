/**
 * Central role/route access rules.
 *
 * The LMS has three portals (`/admin`, `/instructor`, `/student`). Historically
 * every guard decided "is an admin allowed here?" for itself, which let admins
 * open the whole instructor portal simply by changing the URL. These pure
 * helpers are the single source of truth for dashboard destinations and portal
 * access, so guards, login redirects and tests cannot drift apart again.
 *
 * Admin access to the instructor portal is deliberately limited to the shared
 * grading workspace (manual grading, Excel AI grading and AAGE). Every other
 * instructor screen is instructor-only. This matches the documented AAGE
 * contract while closing the "admin can visit any instructor page" hole.
 */

import { GRADING_ROUTE_PREFIXES } from './grading-navigation';

export type AppRole =
  | 'admin'
  | 'superadmin'
  | 'instructor'
  | 'student'
  | string
  | null
  | undefined;

export const ADMIN_DASHBOARD = '/admin/dashboard';
export const INSTRUCTOR_DASHBOARD = '/instructor/dashboard';
export const STUDENT_DASHBOARD = '/student/dashboard';

/** Landing page for roles this frontend does not know about (e.g. intern). */
export const UNKNOWN_ROLE_HOME = '/';

const DASHBOARD_BY_ROLE: Record<string, string> = {
  admin: ADMIN_DASHBOARD,
  superadmin: ADMIN_DASHBOARD,
  instructor: INSTRUCTOR_DASHBOARD,
  student: STUDENT_DASHBOARD,
};

/**
 * Instructor-workspace routes that admins may use on purpose.
 *
 * Keep this in sync with `GRADING_ROUTE_PREFIXES`; the grading screens share
 * one navigation entry and backend endpoints already allow `instructor|admin`.
 */
export const SHARED_INSTRUCTOR_WORKSPACE_PREFIXES: readonly string[] =
  GRADING_ROUTE_PREFIXES;

export function normalizeRole(role: AppRole): string {
  return typeof role === 'string' ? role.trim().toLowerCase() : '';
}

export function isAdminRole(role: AppRole): boolean {
  const normalized = normalizeRole(role);
  return normalized === 'admin' || normalized === 'superadmin';
}

export function isInstructorRole(role: AppRole): boolean {
  return normalizeRole(role) === 'instructor';
}

export function isStudentRole(role: AppRole): boolean {
  return normalizeRole(role) === 'student';
}

/** Dashboard for a known role; unknown roles stay on the public landing page. */
export function getDashboardRoute(role: AppRole): string {
  return DASHBOARD_BY_ROLE[normalizeRole(role)] ?? UNKNOWN_ROLE_HOME;
}

/** Does a role satisfy one of the canonical portal roles? */
export function roleMatches(role: AppRole, requiredRole: AppRole): boolean {
  const required = normalizeRole(requiredRole);
  if (required === 'admin') return isAdminRole(role);
  if (required === 'instructor') return isInstructorRole(role);
  if (required === 'student') return isStudentRole(role);
  return false;
}

export function pathMatchesPrefix(
  pathname: string | null | undefined,
  prefix: string
): boolean {
  if (!pathname || !prefix) return false;
  // Callers occasionally pass a full URL (pathname + query/hash); compare only
  // the path portion so query strings cannot change authorization decisions.
  const path = pathname.split('?')[0].split('#')[0];
  return path === prefix || path.startsWith(`${prefix}/`);
}

export function pathMatchesAnyPrefix(
  pathname: string | null | undefined,
  prefixes: readonly string[]
): boolean {
  return prefixes.some((prefix) => pathMatchesPrefix(pathname, prefix));
}

/** Is this a grading/AAGE screen that admins are allowed to share? */
export function isSharedInstructorWorkspacePath(
  pathname: string | null | undefined
): boolean {
  return pathMatchesAnyPrefix(pathname, SHARED_INSTRUCTOR_WORKSPACE_PREFIXES);
}

/**
 * Portal rule for `/instructor/*`.
 *
 * Instructors may use every instructor screen. Admins may only use the
 * explicitly shared grading workspace. Students, interns, unauthenticated
 * visitors and unknown roles are denied.
 */
export function canAccessInstructorPortal(
  role: AppRole,
  pathname: string | null | undefined
): boolean {
  if (isInstructorRole(role)) return true;
  if (isAdminRole(role)) return isSharedInstructorWorkspacePath(pathname);
  return false;
}

/** General portal rule used by route guards and permissions helpers. */
export function canAccessAppPath(
  role: AppRole,
  pathname: string | null | undefined
): boolean {
  const path = pathname || '';
  if (path.startsWith('/admin')) return isAdminRole(role);
  if (path.startsWith('/instructor')) return canAccessInstructorPortal(role, path);
  if (path.startsWith('/student')) return isStudentRole(role);
  return true;
}

/**
 * Return a same-origin path suitable for a post-login redirect.
 *
 * `null` means "ignore the requested redirect". This blocks open redirects
 * (`https://evil.example`, `//evil.example`) and bouncing back into auth pages.
 */
export function safeInternalPath(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') return null;
  const value = raw.trim();
  if (!value || !value.startsWith('/')) return null;
  if (value.startsWith('//') || value.startsWith('/\\')) return null;
  if (value === '/auth' || value.startsWith('/auth/')) return null;
  return value;
}

/**
 * Decide where to send a user after login (or when an authenticated user
 * opens the login page).
 *
 * Prefer the same-origin page they were originally sent to login from, but
 * only when their role can actually open it. Otherwise fall back to the
 * role-specific dashboard. Unknown roles go to the public landing page so they
 * never bounce through a portal guard that would reject them.
 */
export function resolvePostLoginPath(
  role: AppRole,
  requestedPath?: string | null
): string {
  const requested = safeInternalPath(requestedPath);
  if (requested && canAccessAppPath(role, requested)) {
    return requested;
  }
  return getDashboardRoute(role);
}
