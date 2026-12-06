'use client';

/**
 * Backwards-compatible entry point.
 *
 * There used to be two independent `AdminGuard` implementations (this file and
 * `admin-guard.tsx`) with different redirect/loading behaviour. Importing one
 * or the other is error-prone, so both paths now resolve to the same guard.
 */
export { AdminGuard } from './admin-guard';
