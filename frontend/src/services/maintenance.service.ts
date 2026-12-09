/**
 * Maintenance Mode Service
 * 
 * Handles checking and managing maintenance mode status
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:5000/api/v1';

export interface MaintenanceStatus {
  maintenance_mode: boolean;
  message?: string;
  start_time?: string;
  estimated_end_time?: string;
  show_countdown?: boolean;
  current_time: string;
}

class MaintenanceService {
  // Short-lived cache so navigating between pages does not fire a maintenance
  // request on every route change on slow or metered connections.
  private static readonly CACHE_MS = 60_000;
  private cache: { status: MaintenanceStatus; at: number } | null = null;
  private inFlight: Promise<MaintenanceStatus> | null = null;

  /**
   * Check if the system is in maintenance mode
   */
  async checkMaintenanceMode(options: { force?: boolean } = {}): Promise<MaintenanceStatus> {
    if (
      !options.force &&
      this.cache &&
      Date.now() - this.cache.at < MaintenanceService.CACHE_MS
    ) {
      return this.cache.status;
    }

    // Share an in-flight request so two route changes cannot double the load.
    if (this.inFlight) return this.inFlight;

    this.inFlight = (async (): Promise<MaintenanceStatus> => {
      const controller =
        typeof AbortController !== 'undefined' ? new AbortController() : null;
      const timer = controller
        ? setTimeout(() => controller.abort(), 10_000)
        : null;

      try {
        const url = `${API_URL}/maintenance/status`;
        console.log('[MaintenanceService] Checking maintenance mode from:', url);

        const response = await fetch(url, {
          method: 'GET',
          headers: {
            'Content-Type': 'application/json',
          },
          signal: controller?.signal,
        });

        console.log('[MaintenanceService] Response status:', response.status, response.statusText);

        if (!response.ok) {
          console.warn('[MaintenanceService] API request failed, assuming not in maintenance');
          // If endpoint fails, assume not in maintenance
          const status: MaintenanceStatus = {
            maintenance_mode: false,
            current_time: new Date().toISOString(),
          };
          this.cache = { status, at: Date.now() };
          return status;
        }

        const data = await response.json() as MaintenanceStatus;
        this.cache = { status: data, at: Date.now() };
        console.log('[MaintenanceService] Maintenance status data:', data);
        return data;
      } catch (error) {
        console.error('[MaintenanceService] Error checking maintenance mode:', error);
        // On error, assume not in maintenance to allow access
        const status: MaintenanceStatus = {
          maintenance_mode: false,
          current_time: new Date().toISOString(),
        };
        this.cache = { status, at: Date.now() };
        return status;
      } finally {
        if (timer) clearTimeout(timer);
      }
    })().finally(() => {
      this.inFlight = null;
    });

    return this.inFlight;
  }

  /**
   * Get detailed maintenance information
   */
  async getMaintenanceInfo(): Promise<MaintenanceStatus> {
    const controller =
      typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller
      ? setTimeout(() => controller.abort(), 10_000)
      : null;
    try {
      const response = await fetch(`${API_URL}/maintenance/info`, {
        method: 'GET',
        headers: {
          'Content-Type': 'application/json',
        },
        signal: controller?.signal,
      });

      if (!response.ok) {
        return {
          maintenance_mode: false,
          current_time: new Date().toISOString(),
        };
      }

      const data = await response.json() as MaintenanceStatus;
      return data;
    } catch (error) {
      console.error('Error getting maintenance info:', error);
      return {
        maintenance_mode: false,
        current_time: new Date().toISOString(),
      };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  /**
   * Check if current user is admin (can bypass maintenance)
   */
  isAdminUser(): boolean {
    try {
      const userStr = localStorage.getItem('user');
      console.log('[MaintenanceService] Checking admin status, user data:', userStr ? 'exists' : 'not found');
      
      if (!userStr) return false;

      const user = JSON.parse(userStr);
      // `/users/me` serializes role as a string; older cached payloads may use
      // an object with `{ name }`. Support both so admins always bypass
      // maintenance mode.
      const role =
        typeof user?.role === 'string' ? user.role : user?.role?.name;
      const normalized = typeof role === 'string' ? role.toLowerCase() : '';
      const isAdmin = normalized === 'admin' || normalized === 'superadmin';
      console.log('[MaintenanceService] User role:', role, 'isAdmin:', isAdmin);
      
      return isAdmin;
    } catch (error) {
      console.error('[MaintenanceService] Error checking admin status:', error);
      return false;
    }
  }

  /**
   * Check if current route should be accessible during maintenance
   */
  isExemptRoute(pathname: string): boolean {
    const exemptRoutes = [
      '/login',
      '/auth/login',
      '/maintenance',
      '/admin', // All admin routes
    ];

    const isExempt = exemptRoutes.some(route => pathname.startsWith(route));
    console.log('[MaintenanceService] Checking if', pathname, 'is exempt:', isExempt);
    return isExempt;
  }
}

export const maintenanceService = new MaintenanceService();
