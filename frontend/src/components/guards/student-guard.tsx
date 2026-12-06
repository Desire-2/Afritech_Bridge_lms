'use client';

import { useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import { getDashboardRoute, isStudentRole } from '@/lib/role-access';

/**
 * Protects the student portal. Only students may enter. Other authenticated
 * roles are redirected to their own dashboard; anonymous visitors go to login
 * with a return path.
 */
export function StudentGuard({ children }: { children: React.ReactNode }) {
  const { user, isLoading, isAuthenticated } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const canAccess = isStudentRole(user?.role);

  useEffect(() => {
    if (isLoading) return;

    if (!isAuthenticated) {
      const currentPath = pathname || '/student/dashboard';
      router.replace(`/auth/login?redirect=${encodeURIComponent(currentPath)}`);
      return;
    }

    if (!canAccess) {
      router.replace(user?.role ? getDashboardRoute(user.role) : '/auth/login');
    }
  }, [canAccess, isAuthenticated, isLoading, pathname, router, user?.role]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gradient-to-br from-blue-50 via-indigo-50 to-purple-50 dark:from-gray-900 dark:to-gray-800">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-blue-500 mx-auto mb-4"></div>
          <p className="text-lg mb-2 text-gray-700 dark:text-gray-300">Loading your dashboard...</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated || !canAccess) {
    return null;
  }

  return <>{children}</>;
}
