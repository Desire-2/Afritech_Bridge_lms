'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import { getDashboardRoute, normalizeRole } from '@/lib/role-access';

const KNOWN_ROLES = new Set(['admin', 'superadmin', 'instructor', 'student']);

/**
 * A component that redirects users to their appropriate dashboard based on authentication status and role
 */
export default function RootRedirect() {
  const { isAuthenticated, isLoading, user } = useAuth();
  const router = useRouter();

  useEffect(() => {
    // Only redirect after authentication check is complete
    if (isLoading) return;

    if (isAuthenticated && user) {
      const role = normalizeRole(user.role);
      // Unknown roles (e.g. interns) stay on the public landing page rather
      // than bouncing into a portal guard that would reject them forever.
      if (KNOWN_ROLES.has(role)) {
        router.push(getDashboardRoute(role));
      }
    }
    // If not authenticated, the landing page will be shown
  }, [isAuthenticated, isLoading, user, router]);

  // This component doesn't render anything as it's just for redirection
  return null;
}
