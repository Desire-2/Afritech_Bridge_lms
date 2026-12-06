'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import {
  getDashboardRoute,
  roleMatches,
} from '@/lib/role-access';
import { UnauthorizedAccess } from './UnauthorizedAccess';

type GuardRole = 'admin' | 'instructor' | 'student';

interface RoleGuardProps {
  children: React.ReactNode;
  requiredRole: GuardRole;
  redirectOnFail?: boolean; // If true, redirects immediately. If false, shows unauthorized page
  pageName?: string;
}

/**
 * Enhanced role-based guard component that can either redirect or show unauthorized page.
 * Uses the same central role rules as the portal-specific guards.
 */
export function RoleGuard({ 
  children, 
  requiredRole, 
  redirectOnFail = true, 
  pageName = 'page' 
}: RoleGuardProps) {
  const { user, isLoading, isAuthenticated } = useAuth();
  const router = useRouter();
  const [showUnauthorized, setShowUnauthorized] = useState(false);

  const hasRequiredRole = roleMatches(user?.role, requiredRole);

  useEffect(() => {
    if (isLoading) return;

    // If not authenticated, redirect to login
    if (!isAuthenticated) {
      router.replace('/auth/login');
      return;
    }

    // If authenticated but doesn't have the required role
    if (!hasRequiredRole) {
      if (redirectOnFail) {
        router.replace(getDashboardRoute(user?.role));
      } else {
        setShowUnauthorized(true);
      }
    }
  }, [hasRequiredRole, isAuthenticated, isLoading, redirectOnFail, router, user?.role]);

  // Show loading while checking authentication
  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-slate-900 text-white">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-green-500 mx-auto mb-4"></div>
          <p className="text-lg">Checking permissions...</p>
        </div>
      </div>
    );
  }

  // If not authenticated, show loading (will redirect via useEffect)
  if (!isAuthenticated) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-slate-900 text-white">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-green-500 mx-auto mb-4"></div>
          <p className="text-lg">Redirecting to login...</p>
        </div>
      </div>
    );
  }

  // If user doesn't have required role and we're not redirecting, show unauthorized page
  if (!hasRequiredRole && showUnauthorized) {
    return <UnauthorizedAccess requiredRole={requiredRole} pageName={pageName} />;
  }

  // If user doesn't have required role and we're redirecting, show loading
  if (!hasRequiredRole && redirectOnFail) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-slate-900 text-white">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-green-500 mx-auto mb-4"></div>
          <p className="text-lg">Redirecting...</p>
        </div>
      </div>
    );
  }

  // User has the required role, render children
  return <>{children}</>;
}

// Convenience components for specific roles
export function AdminGuard({ children, redirectOnFail = true, pageName = 'admin page' }: Omit<RoleGuardProps, 'requiredRole'>) {
  return (
    <RoleGuard requiredRole="admin" redirectOnFail={redirectOnFail} pageName={pageName}>
      {children}
    </RoleGuard>
  );
}

export function InstructorGuard({ children, redirectOnFail = true, pageName = 'instructor page' }: Omit<RoleGuardProps, 'requiredRole'>) {
  return (
    <RoleGuard requiredRole="instructor" redirectOnFail={redirectOnFail} pageName={pageName}>
      {children}
    </RoleGuard>
  );
}

export function StudentGuard({ children, redirectOnFail = true, pageName = 'student page' }: Omit<RoleGuardProps, 'requiredRole'>) {
  return (
    <RoleGuard requiredRole="student" redirectOnFail={redirectOnFail} pageName={pageName}>
      {children}
    </RoleGuard>
  );
}
