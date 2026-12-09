import apiClient, {
  AUTH_REQUEST_TIMEOUT_MS,
  withTransientRetry,
} from '@/lib/api-client';
import { ApiErrorHandler } from '@/lib/error-handler';
import {
  LoginRequest,
  RegisterRequest,
  AuthResponse,
  User,
  PasswordResetRequest,
  PasswordResetConfirm,
} from '@/types/api';

export class AuthService {
  private static readonly BASE_PATH = '/auth';

  static async login(credentials: LoginRequest): Promise<AuthResponse> {
    try {
      // Retry on dropped connections, sleeping backends, and intermittent DNS
      // failures. Login is safe to repeat and this gives flaky mobile networks
      // a few chances before surfacing an error.
      return await withTransientRetry(
        async () => {
          const response = await apiClient.post(`${this.BASE_PATH}/login`, credentials, {
            timeout: AUTH_REQUEST_TIMEOUT_MS,
          });
          return response.data;
        },
        { attempts: 3, delayMs: 1500 }
      );
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async register(userData: RegisterRequest): Promise<AuthResponse> {
    try {
      const response = await apiClient.post(`${this.BASE_PATH}/register`, userData, {
        timeout: AUTH_REQUEST_TIMEOUT_MS,
      });
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async logout(): Promise<void> {
    try {
      await apiClient.post(`${this.BASE_PATH}/logout`, undefined, { timeout: 15_000 });
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async refreshToken(): Promise<{ access_token: string }> {
    try {
      const refreshToken = localStorage.getItem('refreshToken');
      if (!refreshToken) {
        throw new Error('No refresh token available');
      }

      const response = await apiClient.post(`${this.BASE_PATH}/refresh`, {}, {
        headers: {
          Authorization: `Bearer ${refreshToken}`,
        },
        timeout: 30_000,
      });
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async requestPasswordReset(data: PasswordResetRequest): Promise<{ message: string }> {
    try {
      const response = await apiClient.post(`${this.BASE_PATH}/request-password-reset`, data, {
        timeout: AUTH_REQUEST_TIMEOUT_MS,
      });
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async confirmPasswordReset(data: PasswordResetConfirm): Promise<{ message: string }> {
    try {
      const response = await apiClient.post(`${this.BASE_PATH}/reset-password`, data, {
        timeout: AUTH_REQUEST_TIMEOUT_MS,
      });
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async getCurrentUser(): Promise<User> {
    try {
      // Retried: session restore happens on page load, when a phone is most
      // likely to be transitioning between networks.
      return await withTransientRetry(
        async () => {
          const response = await apiClient.get('/users/me', {
            timeout: AUTH_REQUEST_TIMEOUT_MS,
          });
          return response.data;
        },
        { attempts: 3, delayMs: 1500 }
      );
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async updateProfile(data: Partial<User>): Promise<User> {
    try {
      const response = await apiClient.put('/users/me', data);
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  static async changePassword(oldPassword: string, newPassword: string): Promise<{ message: string }> {
    try {
      const response = await apiClient.put('/users/me/password', {
        old_password: oldPassword,
        new_password: newPassword,
      });
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }

  // Backend-compatible variant (POST /auth/change-password). Kept separate
  // from the PUT /users/me/password overload above — TypeScript forbids
  // duplicate method names, and no current caller uses this signature.
  static async changePasswordViaAuth(data: { current_password: string; new_password: string }): Promise<{ message: string; must_change_password: boolean }> {
    try {
      const response = await apiClient.post(`${this.BASE_PATH}/change-password`, data);
      return response.data;
    } catch (error) {
      throw ApiErrorHandler.handleError(error);
    }
  }
}