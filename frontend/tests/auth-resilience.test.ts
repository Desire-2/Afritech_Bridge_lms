import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';
import {
  isTransientNetworkError,
  withTransientRetry,
} from '../src/lib/api-client';
import { ApiErrorHandler } from '../src/lib/error-handler';

function axiosError(status?: number): AxiosError {
  const config = { headers: {} } as InternalAxiosRequestConfig;
  const response = status === undefined
    ? undefined
    : ({
        data: {},
        status,
        statusText: 'error',
        headers: {},
        config,
      } as AxiosResponse);
  return new AxiosError(
    status === undefined ? 'Network Error' : `Request failed with status code ${status}`,
    status === undefined ? 'ERR_NETWORK' : 'ERR_BAD_RESPONSE',
    config,
    undefined,
    response
  );
}

test('network failures are classified as transient', () => {
  assert.equal(isTransientNetworkError(axiosError()), true);
  assert.equal(isTransientNetworkError(axiosError(502)), true);
  assert.equal(isTransientNetworkError(axiosError(503)), true);
  assert.equal(isTransientNetworkError(axiosError(504)), true);
  assert.equal(isTransientNetworkError(axiosError(401)), false);
  assert.equal(isTransientNetworkError(axiosError(422)), false);
  assert.equal(isTransientNetworkError(new Error('boom')), false);
});

test('withTransientRetry retries a dropped connection once', async () => {
  let attempts = 0;
  const result = await withTransientRetry(
    async () => {
      attempts += 1;
      if (attempts === 1) throw axiosError();
      return 'ok';
    },
    { attempts: 2, delayMs: 0 }
  );

  assert.equal(result, 'ok');
  assert.equal(attempts, 2);
});

test('withTransientRetry does not retry rejected credentials', async () => {
  let attempts = 0;
  await assert.rejects(
    () =>
      withTransientRetry(
        async () => {
          attempts += 1;
          throw axiosError(401);
        },
        { attempts: 2, delayMs: 0 }
      ),
    (error: unknown) => error instanceof AxiosError && error.response?.status === 401
  );
  assert.equal(attempts, 1);
});

test('network errors are surfaced with a dedicated code and string message', () => {
  const handled = ApiErrorHandler.handleError(axiosError());

  assert.equal(handled.error_type, 'network_error');
  assert.equal(handled.code, 'NETWORK_ERROR');
  assert.equal(handled.status, 0);
  assert.equal(typeof handled.message, 'string');
  assert.match(handled.message, /server|connection/i);
});

test('timeouts are reported separately from a plain offline error', () => {
  const config = { headers: {} } as InternalAxiosRequestConfig;
  const timeout = new AxiosError(
    'timeout of 90000ms exceeded',
    'ECONNABORTED',
    config
  );

  const handled = ApiErrorHandler.handleError(timeout);
  assert.equal(handled.code, 'TIMEOUT');
  assert.equal(handled.error_type, 'network_error');
  assert.match(handled.message, /took too long/i);
});

test('gateway errors are treated as temporary unavailability', () => {
  const handled = ApiErrorHandler.handleError(axiosError(503));
  assert.equal(handled.error_type, 'server_unavailable');
  assert.equal(handled.status, 503);
  assert.match(handled.message, /temporarily unavailable/i);
});
