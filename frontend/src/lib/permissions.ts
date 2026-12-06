import {
  canAccessAppPath,
  getDashboardRoute as getRoleDashboardRoute,
} from './role-access';

// User roles enumeration
export enum UserRole {
  ADMIN = 'admin',
  INSTRUCTOR = 'instructor',
  STUDENT = 'student'
}

// Permission types
export type Permission = 
  | 'read_courses'
  | 'write_courses'
  | 'delete_courses'
  | 'read_users'
  | 'write_users'
  | 'delete_users'
  | 'read_analytics'
  | 'manage_system'
  | 'grade_assignments'
  | 'create_content';

// Role-based permissions mapping
export const rolePermissions: Record<UserRole, Permission[]> = {
  [UserRole.ADMIN]: [
    'read_courses',
    'write_courses', 
    'delete_courses',
    'read_users',
    'write_users',
    'delete_users',
    'read_analytics',
    'manage_system',
    'grade_assignments',
    'create_content'
  ],
  [UserRole.INSTRUCTOR]: [
    'read_courses',
    'write_courses',
    'read_users',
    'grade_assignments',
    'create_content'
  ],
  [UserRole.STUDENT]: [
    'read_courses'
  ]
};

// Check if user has specific permission
export function hasPermission(userRole: UserRole, permission: Permission): boolean {
  return rolePermissions[userRole]?.includes(permission) ?? false;
}

/**
 * Check if a user can open a specific route.
 *
 * Delegates to the central role-access rules so admin access to instructor
 * screens cannot be granted here while a guard denies it elsewhere. Portals are
 * strictly separated: admins can open `/admin`, instructors `/instructor` and
 * students `/student`.
 */
export function canAccessRoute(userRole: UserRole | string, route: string): boolean {
  return canAccessAppPath(userRole, route);
}

// Get dashboard route based on user role
export function getDashboardRoute(userRole: UserRole | string | null | undefined): string {
  return getRoleDashboardRoute(userRole);
}

// RolePermissions utility class for easier access
export const RolePermissions = {
  hasPermission,
  canAccessRoute,
  getDashboardRoute,
  rolePermissions
};
