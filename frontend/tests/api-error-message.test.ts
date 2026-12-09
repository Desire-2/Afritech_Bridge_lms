import { test } from 'node:test';
import assert from 'node:assert/strict';
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import {
  errorMessage,
  extractErrorCode,
  extractErrorDetails,
  extractErrorMessage,
} from '../src/lib/api-error-message';
import { ApiErrorHandler as LegacyApiErrorHandler } from '../src/lib/error-handler';
import { ApiErrorHandler as ServiceApiErrorHandler } from '../src/services/ApiErrorHandler';
import apiClient from '../src/lib/api-client';
import AageService, { AageError } from '../src/services/aage.service';

const aageErrorBody = {
  success: false,
  error: {
    code: 'rubric_graded_locked',
    message:
      'rubric has 2 graded submission(s) or is approved; acknowledge the change to fork a new draft',
    details: [{ graded_results: 2, fork_required: true }],
  },
};

function axiosErrorWithBody(status: number, data: unknown): AxiosError {
  const config = { headers: {} } as InternalAxiosRequestConfig;
  const response = {
    data,
    status,
    statusText: 'error',
    headers: {},
    config,
  } as AxiosResponse;
  return new AxiosError('Request failed with status code ' + status, 'ERR_BAD_REQUEST', config, undefined, response);
}

test('extractErrorMessage never returns the nested error object', () => {
  const message = extractErrorMessage(aageErrorBody);
  assert.equal(typeof message, 'string');
  assert.match(message as string, /graded submission/);
  assert.doesNotMatch(message as string, /\[object Object\]/);
});

test('extractErrorMessage handles bare, nested and alternative error shapes', () => {
  assert.equal(extractErrorMessage('Plain failure'), 'Plain failure');
  assert.equal(extractErrorMessage({ code: 'X', message: 'Top level' }), 'Top level');
  assert.equal(extractErrorMessage({ error: 'String error' }), 'String error');
  assert.equal(extractErrorMessage({ detail: 'FastAPI detail' }), 'FastAPI detail');
  assert.equal(extractErrorMessage({ detail: { msg: 'Validation failed' } }), 'Validation failed');
  assert.equal(extractErrorMessage({ message: { message: 'Deep' } }), 'Deep');
  assert.equal(extractErrorMessage({ message: '[object Object]' }), undefined);
  assert.equal(extractErrorMessage({ message: '   ' }), undefined);
});

test('extractErrorCode and extractErrorDetails read nested envelopes', () => {
  assert.equal(extractErrorCode(aageErrorBody), 'rubric_graded_locked');
  assert.deepEqual(extractErrorDetails(aageErrorBody), [
    { graded_results: 2, fork_required: true },
  ]);
  assert.equal(extractErrorCode({ error_type: 'authentication_error' }), 'authentication_error');
});

test('errorMessage always falls back to a string', () => {
  assert.equal(errorMessage(new Error('Boom'), 'fallback'), 'Boom');
  assert.equal(errorMessage({ error: { message: 'Nested' } }, 'fallback'), 'Nested');
  assert.equal(errorMessage({ error: { code: 'X', details: [], message: 'Nested' } }, 'fallback'), 'Nested');
  assert.equal(errorMessage(null, 'fallback'), 'fallback');
  assert.equal(errorMessage({ message: { message: '[object Object]' } }, 'fallback'), 'fallback');
});

test('legacy error handler collapses AAGE envelopes into a display string', () => {
  const handled = LegacyApiErrorHandler.handleError(axiosErrorWithBody(409, aageErrorBody));
  assert.equal(typeof handled.message, 'string');
  assert.match(handled.message, /graded submission/);
  assert.equal(handled.status, 409);
  assert.equal(handled.code, 'rubric_graded_locked');
  assert.deepEqual(handled.details, [{ graded_results: 2, fork_required: true }]);
});

test('service error handler collapses nested error objects into a display string', () => {
  const handled = ServiceApiErrorHandler.handleError({
    response: { status: 409, data: aageErrorBody },
  });
  assert.equal(typeof handled.message, 'string');
  assert.match(handled.message, /graded submission/);
  assert.equal(handled.code, 'rubric_graded_locked');
  assert.deepEqual(handled.details, [{ graded_results: 2, fork_required: true }]);
});

test('AAGE updateRubric preserves structured 409 code, details and status', async () => {
  const originalPut = apiClient.put;
  apiClient.put = (async () => {
    throw axiosErrorWithBody(409, aageErrorBody);
  }) as typeof apiClient.put;

  try {
    await assert.rejects(
      () => AageService.updateRubric(7, {} as never),
      (error: unknown) => {
        assert.ok(error instanceof AageError);
        assert.equal(error.code, 'rubric_graded_locked');
        assert.equal(error.status, 409);
        assert.deepEqual(error.details, [{ graded_results: 2, fork_required: true }]);
        assert.equal(typeof error.message, 'string');
        return true;
      }
    );
  } finally {
    apiClient.put = originalPut;
  }
});
