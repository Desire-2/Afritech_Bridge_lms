'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import { canAccessInstructorPortal, getDashboardRoute } from '@/lib/role-access';

/**
 * Protects the instructor portal.
 *
 * Instructors may open every instructor screen. Admins are only allowed in the
 * shared grading workspace (manual grading, Excel AI grading and AAGE); any
 * other instructor URL redirects them back to the admin dashboard. Students and
 * unknown roles are redirected to their own portal (or login).
 *
 * The old version checked the role once and cached the result, so a role that
 * was allowed on one route stayed allowed after client-side navigation to a
 * different instructor route. The check below is derived from the current
 * pathname on every render instead.
 */
export function InstructorGuard({ children }: { children: React.ReactNode }) {
  const { user, isLoading, isAuthenticated } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const canAccess = canAccessInstructorPortal(user?.role, pathname);

  useEffect(() => {
    if (isLoading) return;

    // Not signed in: remember where the visitor was heading.
    if (!isAuthenticated) {
      const currentPath = pathname || '/instructor/dashboard';
      router.replace(`/auth/login?redirect=${encodeURIComponent(currentPath)}`);
      return;
    }

    // Signed in with a role/portal mismatch: send them to their own dashboard.
    if (!canAccess) {
      router.replace(getDashboardRoute(user?.role));
    }
  }, [canAccess, isAuthenticated, isLoading, pathname, router, user?.role]);

  // Wait for authentication/path resolution before deciding what to render.
  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gradient-to-br from-blue-50 via-indigo-50 to-purple-50 dark:from-gray-900 dark:to-gray-800">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-sky-500 mx-auto mb-4"></div>
          <p className="text-lg text-gray-700 dark:text-gray-300">Loading instructor dashboard...</p>
        </div>
      </div>
    );
  }

  // Never render instructor content while the redirect is in flight.
  if (!isAuthenticated || !canAccess) {
    return null;
  }

  return <>{children}</>;
}
