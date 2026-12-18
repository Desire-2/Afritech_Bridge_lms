'use client';

/**
 * Reusable media upload field with progress, cancel and retry.
 *
 * Additive: does not replace any existing input (URL fields, base64 image
 * paste, legacy FileUploadService flows keep working alongside it).
 */
import React, { useCallback, useRef, useState } from 'react';
import {
  uploadMedia,
  MediaUploadError,
  MediaPurpose,
  UploadedMedia,
} from '@/services/media-upload.service';

export interface MediaUploadFieldProps {
  purpose: MediaPurpose;
  /** Required for cover/video/thumbnail/resource once the entity exists. */
  courseId?: number;
  lessonId?: number;
  accept?: string;
  label?: string;
  hint?: string;
  disabled?: boolean;
  /** Currently stored object key (from the API), shown as "attached". */
  currentKey?: string | null;
  /** Called after the upload AND confirm step succeeded (key only). */
  onUploaded: (media: UploadedMedia) => void;
  /** Called when the user clears the attached media. */
  onCleared?: () => void;
  className?: string;
}

type Status = 'idle' | 'uploading' | 'error' | 'done';

export default function MediaUploadField({
  purpose,
  courseId,
  lessonId,
  accept,
  label,
  hint,
  disabled,
  currentKey,
  onUploaded,
  onCleared,
  className = '',
}: MediaUploadFieldProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const lastFileRef = useRef<File | null>(null);

  const [status, setStatus] = useState<Status>('idle');
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);

  const runUpload = useCallback(
    async (file: File) => {
      lastFileRef.current = file;
      setFileName(file.name);
      setStatus('uploading');
      setError(null);
      setProgress(0);
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        const uploaded = await uploadMedia(file, {
          purpose,
          courseId,
          lessonId,
          onProgress: setProgress,
          signal: controller.signal,
        });
        setStatus('done');
        setProgress(100);
        onUploaded(uploaded);
      } catch (err) {
        if (err instanceof MediaUploadError && err.message === 'Upload cancelled') {
          setStatus('idle');
          setProgress(0);
          return;
        }
        setStatus('error');
        setError(
          err instanceof MediaUploadError
            ? err.message
            : 'Upload failed. Your form data was kept — try again.'
        );
      } finally {
        abortRef.current = null;
      }
    },
    [purpose, courseId, lessonId, onUploaded]
  );

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) void runUpload(file);
    // allow re-selecting the same file after a retry
    e.target.value = '';
  };

  const handleCancel = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStatus('idle');
    setProgress(0);
  };

  const handleRetry = () => {
    if (lastFileRef.current) void runUpload(lastFileRef.current);
  };

  const handleClear = () => {
    setStatus('idle');
    setProgress(0);
    setError(null);
    setFileName(null);
    lastFileRef.current = null;
    onCleared?.();
  };

  const attached = Boolean(currentKey) || status === 'done';

  return (
    <div className={`rounded-lg border border-gray-200 p-3 ${className}`}>
      {label && (
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {label}
        </label>
      )}

      {attached && status !== 'uploading' ? (
        <div className="flex items-center justify-between gap-2 text-sm">
          <span className="truncate text-green-700">
            ✓ Attached{fileName ? `: ${fileName}` : ''}
          </span>
          <div className="flex gap-2 shrink-0">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              className="text-blue-600 hover:underline"
              disabled={disabled}
            >
              Replace
            </button>
            {onCleared && (
              <button
                type="button"
                onClick={handleClear}
                className="text-red-600 hover:underline"
                disabled={disabled}
              >
                Remove
              </button>
            )}
          </div>
        </div>
      ) : status === 'uploading' ? (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-sm">
            <span className="truncate text-gray-600">
              Uploading {fileName}…
            </span>
            <button
              type="button"
              onClick={handleCancel}
              className="text-red-600 hover:underline shrink-0"
            >
              Cancel
            </button>
          </div>
          <div className="h-2 w-full rounded bg-gray-200 overflow-hidden">
            <div
              className="h-2 bg-blue-500 transition-all"
              style={{ width: `${progress}%` }}
            />
          </div>
          <div className="text-xs text-gray-500">{progress}%</div>
        </div>
      ) : status === 'error' ? (
        <div className="space-y-2">
          <p className="text-sm text-red-600">{error}</p>
          <div className="flex gap-3 text-sm">
            <button
              type="button"
              onClick={handleRetry}
              className="rounded bg-red-600 px-3 py-1 text-white hover:bg-red-700"
            >
              Retry
            </button>
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              className="text-blue-600 hover:underline"
            >
              Choose another file
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={disabled}
          className="w-full rounded border border-dashed border-gray-300 px-3 py-2 text-sm text-gray-600 hover:border-blue-400 hover:text-blue-600 disabled:opacity-50"
        >
          Choose file
        </button>
      )}

      {hint && status === 'idle' && !attached && (
        <p className="mt-1 text-xs text-gray-500">{hint}</p>
      )}

      <input
        ref={inputRef}
        type="file"
        accept={accept}
        onChange={handleFileChange}
        className="hidden"
        disabled={disabled}
      />
    </div>
  );
}
