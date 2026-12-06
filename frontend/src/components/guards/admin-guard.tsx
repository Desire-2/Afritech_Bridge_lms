'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import { getDashboardRoute, isAdminRole } from '@/lib/role-access';

/**
 * Protects the admin portal. Admins (including `superadmin`) may enter; every
 * other authenticated role is redirected to its own dashboard and anonymous
 * visitors are sent to login with a return path.
 */
export function AdminGuard({ children }: { children: React.ReactNode }) {
  const { user, isLoading, isAuthenticated } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const canAccess = isAdminRole(user?.role);

  useEffect(() => {
    if (isLoading) return;

    if (!isAuthenticated) {
      const currentPath = pathname || '/admin/dashboard';
      router.replace(`/auth/login?redirect=${encodeURIComponent(currentPath)}`);
      return;
    }

    if (!canAccess) {
      router.replace(getDashboardRoute(user?.role));
    }
  }, [canAccess, isAuthenticated, isLoading, pathname, router, user?.role]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gradient-to-br from-blue-50 via-indigo-50 to-purple-50 dark:from-gray-900 dark:to-gray-800">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-purple-500 mx-auto mb-4"></div>
          <p className="text-lg text-gray-700 dark:text-gray-300">Loading admin dashboard...</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated || !canAccess) {
    return null;
  }

  return <>{children}</>;
}
