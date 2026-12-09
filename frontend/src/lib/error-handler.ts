import { AxiosError } from 'axios';
import { ApiError } from '@/types/api';
import {
  errorMessage,
  extractErrorCode,
  extractErrorDetails,
  extractErrorMessage,
} from '@/lib/api-error-message';

export class ApiErrorHandler {
  static handleError(error: unknown): ApiError {
    if (error instanceof AxiosError) {
      const status = error.response?.status;
      const payload: unknown = error.response?.data;

      // No response at all: offline, DNS failure, CORS rejection, or timeout.
      // Surface a dedicated code so the UI can distinguish "your internet is
      // down" from "the server rejected your credentials".
      if (status === undefined) {
        const timedOut =
          error.code === 'ECONNABORTED' ||
          error.code === 'ETIMEDOUT' ||
          /timeout/i.test(error.message || '');
        return {
          message: timedOut
            ? 'The server took too long to respond. Your connection may be slow - please try again.'
            : 'Unable to reach the server on this network. This can happen with weak signal, captive Wi-Fi, VPN/DNS filtering, or a network that blocks this service. Try another network, then try again.',
          status: 0,
          error_type: 'network_error',
          code: timedOut ? 'TIMEOUT' : 'NETWORK_ERROR',
          details: {},
        };
      }

      // Backend error envelopes vary (message, error object, detail, ...).
      // Always collapse them to a string: rendering the nested
      // `{ code, details, message }` object throws React error #31.
      const message = extractErrorMessage(payload) || error.message;
      const details = extractErrorDetails(payload) ?? {};
      const code = extractErrorCode(payload);
      const errorType = payload && typeof payload === 'object'
        ? ((payload as Record<string, unknown>).error_type as string | undefined)
        : undefined;

      // Handle specific status codes with enhanced login error handling
      switch (status) {
        case 400:
          return {
            message: message || 'Bad request. Please check your input.',
            status,
            error_type: errorType || 'validation_error',
            details,
            ...(code ? { code } : {}),
          };
        case 401:
          // Enhanced handling for authentication errors
          if (errorType === 'authentication_error') {
            return {
              message,
              status,
              error_type: 'authentication_error',
              details,
              ...(code ? { code } : {}),
            };
          }
          return {
            message: 'Unauthorized. Please log in again.',
            status,
            error_type: 'authentication_error',
            details,
            ...(code ? { code } : {}),
          };
        case 403:
          return {
            // Prefer the server's message (e.g. "This account has been
            // deactivated") over a generic permission-denied string.
            message: message || 'Forbidden. You do not have permission to perform this action.',
            status,
            error_type: errorType || 'authorization_error',
            details,
            ...(code ? { code } : {}),
          };
        case 404:
          return {
            message: 'Resource not found.',
            status,
            details,
            ...(code ? { code } : {}),
          };
        case 409:
          return {
            message: message || 'Conflict. The resource already exists.',
            status,
            error_type: 'validation_error',
            details,
            ...(code ? { code } : {}),
          };
        case 422:
          return {
            message: message || 'Validation error. Please check your input.',
            status,
            error_type: 'validation_error',
            details,
            ...(code ? { code } : {}),
          };
        case 500:
          return {
            message: message || 'Internal server error. Please try again later.',
            status,
            error_type: 'server_error',
            details,
            ...(code ? { code } : {}),
          };
        case 502:
        case 503:
        case 504:
          return {
            // Gateway/timeout errors usually arrive as HTML or a generic
            // proxy message, so prefer a clear, actionable string.
            message:
              message && !/request failed with status code/i.test(message)
                ? message
                : 'The server is temporarily unavailable. Please try again in a few moments.',
            status,
            error_type: 'server_unavailable',
            details,
            ...(code ? { code } : {}),
          };
        default:
          return {
            message: message || 'An unexpected error occurred.',
            status,
            details,
            ...(code ? { code } : {}),
          };
      }
    }

    if (error instanceof Error) {
      return {
        message: errorMessage(error, 'An unexpected error occurred.'),
        details: { originalError: error },
      };
    }

    return {
      message: extractErrorMessage(error) || 'An unknown error occurred.',
      details: { originalError: error },
    };
  }

  /**
   * Get user-friendly error message for login-specific errors
   */
  static getLoginErrorMessage(error: ApiError): string {
    const details = (error.details && typeof error.details === 'object'
      ? error.details
      : {}) as Record<string, unknown>;

    if (error.error_type === 'validation_error') {
      if (details.identifier_missing && details.password_missing) {
        return 'Please enter your email/username and password.';
      }
      if (details.identifier_missing) {
        return 'Please enter your email or username.';
      }
      if (details.password_missing) {
        return 'Please enter your password.';
      }
      if (details.invalid_email_format) {
        return 'Please enter a valid email address.';
      }
    }

    if (error.error_type === 'authentication_error') {
      if (details.user_not_found) {
        return 'No account found with this email or username. Please check your credentials or create a new account.';
      }
      if (details.invalid_password) {
        return 'Incorrect password. Please try again or reset your password.';
      }
    }

    return error.message || 'Login failed. Please try again.';
  }

  static isNetworkError(error: unknown): boolean {
    return error instanceof AxiosError && !error.response;
  }

  static isAuthError(error: unknown): boolean {
    return error instanceof AxiosError && error.response?.status === 401;
  }

  static isValidationError(error: unknown): boolean {
    return error instanceof AxiosError && (
      error.response?.status === 400 || 
      error.response?.status === 422
    );
  }

  static getErrorMessage(error: unknown): string {
    return this.handleError(error).message;
  }
}

// Custom error classes for specific use cases
export class AuthenticationError extends Error {
  constructor(message: string = 'Authentication failed') {
    super(message);
    this.name = 'AuthenticationError';
  }
}

export class ValidationError extends Error {
  public details: any;

  constructor(message: string = 'Validation failed', details?: any) {
    super(message);
    this.name = 'ValidationError';
    this.details = details;
  }
}

export class NotFoundError extends Error {
  constructor(resource: string = 'Resource') {
    super(`${resource} not found`);
    this.name = 'NotFoundError';
  }
}

export class PermissionError extends Error {
  constructor(message: string = 'You do not have permission to perform this action') {
    super(message);
    this.name = 'PermissionError';
  }
}