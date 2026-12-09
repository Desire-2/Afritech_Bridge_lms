import axios from 'axios';

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:5001/api/v1';

// Create axios instance with default configuration
const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 60000, // 60 seconds timeout for better reliability with large data operations
  withCredentials: true, // Enable sending cookies and credentials with CORS requests
  headers: {
    'Content-Type': 'application/json',
  },
});

/**
 * One refresh at a time.
 *
 * A page often fires several requests together. When the access token has
 * expired they all receive 401 and previously each one started its own
 * `/auth/refresh` call. On a slow connection those parallel refreshes either
 * timed out or raced each other, burning bandwidth and logging the user out.
 * Sharing the in-flight promise means the token is refreshed once and every
 * queued request retries with the same result.
 */
let refreshPromise: Promise<string | null> | null = null;

function requestTokenRefresh(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      const refreshToken = localStorage.getItem('refreshToken');
      if (!refreshToken) return null;

      const response = await axios.post(
        `${API_BASE_URL}/auth/refresh`,
        {},
        {
          headers: { Authorization: `Bearer ${refreshToken}` },
          // Allow a little more time on mobile/slow links. The old 3 second
          // timeout treated a sluggish connection as an invalid session.
          timeout: 20000,
          withCredentials: true,
        }
      );

      const accessToken: unknown = response.data?.access_token;
      if (typeof accessToken !== 'string' || !accessToken) {
        throw new Error('Refresh response did not include an access token');
      }

      localStorage.setItem('token', accessToken);
      apiClient.defaults.headers.Authorization = `Bearer ${accessToken}`;
      return accessToken;
    })().finally(() => {
      refreshPromise = null;
    });
  }

  return refreshPromise;
}

// Request interceptor to add auth token
apiClient.interceptors.request.use(
  (config) => {
    // Get token from localStorage if available
    if (typeof window !== 'undefined') {
      const token = localStorage.getItem('token');
      if (token) {
        config.headers.Authorization = `Bearer ${token}`;
      }
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Response interceptor for error handling and token refresh
apiClient.interceptors.response.use(
  (response) => {
    return response;
  },
  async (error) => {
    const originalRequest = error.config;

    // Log errors for debugging
    if (error.response) {
      console.log('API Error:', {
        status: error.response.status,
        url: originalRequest.url,
        data: error.response.data
      });
    } else if (error.request) {
      console.error('Network Error: No response received', {
        url: originalRequest.url,
        baseURL: originalRequest.baseURL
      });
    }

    // Don't redirect for login/auth requests - let them handle their own errors
    if (originalRequest.url?.includes('/auth/')) {
      return Promise.reject(error);
    }

    if (error.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true;

      if (!localStorage.getItem('refreshToken')) {
        // No refresh token available, emit custom event for auth context to handle
        if (typeof window !== 'undefined') {
          window.dispatchEvent(new CustomEvent('auth:token-expired'));
        }
        return Promise.reject(error);
      }

      try {
        const accessToken = await requestTokenRefresh();

        if (!accessToken) {
          if (typeof window !== 'undefined') {
            window.dispatchEvent(new CustomEvent('auth:token-expired'));
          }
          return Promise.reject(error);
        }

        // Retry the original request with the shared refreshed token.
        originalRequest.headers.Authorization = `Bearer ${accessToken}`;
        return apiClient(originalRequest);
      } catch (refreshError) {
        const refreshStatus = axios.isAxiosError(refreshError)
          ? refreshError.response?.status
          : undefined;

        if (
          refreshStatus === 400 ||
          refreshStatus === 401 ||
          refreshStatus === 403 ||
          refreshStatus === 422
        ) {
          // The refresh token itself is no longer valid: a real logout.
          console.warn('Refresh token rejected; signing out.');
          if (typeof window !== 'undefined') {
            window.dispatchEvent(new CustomEvent('auth:refresh-failed'));
          }
        } else {
          // Network/timeout: keep the session and let the next request retry
          // instead of forcing a login just because the connection blipped.
          console.warn('Token refresh temporarily failed; session kept for retry.');
        }
        return Promise.reject(refreshError);
      }
    }

    return Promise.reject(error);
  }
);

export default apiClient;