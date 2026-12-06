/**
 * Role/portal boundary tests.
 *
 * These cover the regression where admins could be routed into instructor
 * pages (`/instructor/courses`, `/instructor/grading`, …) that only return
 * instructor-scoped data. Portals are now strictly separated and admins are
 * always returned to the admin portal.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  ADMIN_DASHBOARD,
  INSTRUCTOR_DASHBOARD,
  STUDENT_DASHBOARD,
  canAccessAppPath,
  canAccessInstructorPortal,
  getDashboardRoute,
  isSharedInstructorWorkspacePath,
  resolvePostLoginPath,
  roleMatches,
  safeInternalPath,
} from '../src/lib/role-access';
import { RolePermissions } from '../src/lib/permissions';

test('dashboard routes are canonical for every known role', () => {
  assert.equal(getDashboardRoute('admin'), ADMIN_DASHBOARD);
  assert.equal(getDashboardRoute('superadmin'), ADMIN_DASHBOARD);
  assert.equal(getDashboardRoute('Instructor'), INSTRUCTOR_DASHBOARD);
  assert.equal(getDashboardRoute('student'), STUDENT_DASHBOARD);
  assert.equal(getDashboardRoute(null), '/');
  assert.equal(getDashboardRoute('intern'), '/');
});

test('instructors may use the whole instructor portal', () => {
  for (const path of [
    '/instructor/dashboard',
    '/instructor/courses',
    '/instructor/payments',
    '/instructor/students',
    '/instructor/grading',
  ]) {
    assert.equal(canAccessInstructorPortal('instructor', path), true, path);
  }
});

test('admins may use only the shared grading workspace', () => {
  for (const path of [
    '/instructor/grading',
    '/instructor/grading/assignment/9',
    '/instructor/grading/project/4',
    '/instructor/ai-grading-dashboard',
    '/instructor/assessment-intelligence',
    '/instructor/assessment-intelligence?tab=reviews',
  ]) {
    assert.equal(canAccessInstructorPortal('admin', path), true, path);
    assert.equal(canAccessAppPath('admin', path), true, path);
    assert.equal(isSharedInstructorWorkspacePath(path), true, path);
  }
});

test('admins are denied non-grading instructor pages', () => {
  for (const path of [
    '/instructor',
    '/instructor/dashboard',
    '/instructor/courses',
    '/instructor/courses/12',
    '/instructor/payments',
    '/instructor/profile',
    '/instructor/settings',
    '/instructor/notifications',
    '/instructor/grading-archive',
  ]) {
    assert.equal(canAccessInstructorPortal('admin', path), false, path);
    assert.equal(canAccessAppPath('admin', path), false, path);
  }
});

test('prefix-like instructor paths do not leak access to admins', () => {
  assert.equal(canAccessInstructorPortal('admin', '/instructor/grading-archive'), false);
  assert.equal(canAccessInstructorPortal('admin', '/instructor/courses/../grading'), false);
});

test('students and unknown roles never enter the instructor portal', () => {
  for (const role of ['student', 'intern', null, undefined, '']) {
    assert.equal(canAccessInstructorPortal(role, '/instructor/grading'), false);
    assert.equal(canAccessInstructorPortal(role, '/instructor/dashboard'), false);
  }
});

test('portal-to-portal access is closed', () => {
  assert.equal(canAccessAppPath('admin', '/admin/dashboard'), true);
  assert.equal(canAccessAppPath('admin', '/student/dashboard'), false);
  assert.equal(canAccessAppPath('instructor', '/admin/dashboard'), false);
  assert.equal(canAccessAppPath('instructor', '/student/dashboard'), false);
  assert.equal(canAccessAppPath('student', '/student/dashboard'), true);
  assert.equal(canAccessAppPath('student', '/profile'), true); // public route
});

test('roleMatches lets superadmin satisfy admin-only guards', () => {
  assert.equal(roleMatches('admin', 'admin'), true);
  assert.equal(roleMatches('superadmin', 'admin'), true);
  assert.equal(roleMatches('instructor', 'admin'), false);
  assert.equal(roleMatches('instructor', 'instructor'), true);
  assert.equal(roleMatches('admin', 'instructor'), false);
});

test('RolePermissions.canAccessRoute matches the guards', () => {
  assert.equal(RolePermissions.canAccessRoute('admin', '/instructor/courses'), false);
  assert.equal(RolePermissions.canAccessRoute('admin', '/instructor/grading'), true);
  assert.equal(RolePermissions.canAccessRoute('instructor', '/instructor/courses'), true);
  assert.equal(RolePermissions.canAccessRoute('student', '/instructor/grading'), false);
});

test('safeInternalPath blocks open redirects and auth loops', () => {
  assert.equal(safeInternalPath('/student/dashboard'), '/student/dashboard');
  assert.equal(safeInternalPath('/instructor/grading?tab=1'), '/instructor/grading?tab=1');
  assert.equal(safeInternalPath('  /admin/dashboard  '), '/admin/dashboard');
  assert.equal(safeInternalPath('https://evil.example'), null);
  assert.equal(safeInternalPath('//evil.example'), null);
  assert.equal(safeInternalPath('/\\evil.example'), null);
  assert.equal(safeInternalPath('/auth/login'), null);
  assert.equal(safeInternalPath(null), null);
});

test('post-login redirect keeps allowed requested pages', () => {
  assert.equal(
    resolvePostLoginPath('student', '/student/courses'),
    '/student/courses'
  );
  assert.equal(
    resolvePostLoginPath('instructor', '/instructor/grading/assignment/3'),
    '/instructor/grading/assignment/3'
  );
});

test('post-login redirect sends admins to shared grading workspace', () => {
  assert.equal(
    resolvePostLoginPath('admin', '/instructor/grading?course_id=1&cohort_id=5'),
    '/instructor/grading?course_id=1&cohort_id=5'
  );
  assert.equal(
    resolvePostLoginPath('admin', '/instructor/assessment-intelligence?tab=reviews'),
    '/instructor/assessment-intelligence?tab=reviews'
  );
  assert.equal(resolvePostLoginPath('admin', '/instructor/courses'), ADMIN_DASHBOARD);
});

test('post-login redirect falls back to the role dashboard', () => {
  assert.equal(resolvePostLoginPath('student', '/admin/dashboard'), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('instructor', '/student/dashboard'), INSTRUCTOR_DASHBOARD);
  assert.equal(resolvePostLoginPath('student', null), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('instructor'), INSTRUCTOR_DASHBOARD);
});

test('post-login redirect falls back to the role dashboard', () => {
  assert.equal(resolvePostLoginPath('student', '/admin/dashboard'), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('instructor', '/student/dashboard'), INSTRUCTOR_DASHBOARD);
  assert.equal(resolvePostLoginPath('student', null), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('instructor'), INSTRUCTOR_DASHBOARD);
});

test('post-login redirect ignores unsafe and auth destinations', () => {
  assert.equal(resolvePostLoginPath('student', 'https://evil.example'), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('student', '//evil.example'), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('student', '/auth/login'), STUDENT_DASHBOARD);
  assert.equal(resolvePostLoginPath('intern', '/student/dashboard'), '/');
});
