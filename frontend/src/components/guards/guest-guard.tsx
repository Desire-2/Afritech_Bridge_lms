'use client';

/**
 * Wrapper for guest routes such as the login page.
 *
 * It intentionally renders its children without redirecting authenticated
 * users: LoginForm owns the post-login/destination logic because it needs the
 * `redirect` query parameter and the `force=true` opt-out for switching
 * accounts. Keeping the redirect there avoids two components racing to
 * navigate.
 */
export function GuestGuard({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}
