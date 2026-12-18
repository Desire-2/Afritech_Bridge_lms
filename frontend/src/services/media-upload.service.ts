/**
 * R2 media upload service.
 *
 * Two strategies:
 *  - Files <= BACKEND_UPLOAD_MAX (10 MB): POST through the backend
 *    (`POST /media/upload`) with XHR so we still get progress events.
 *  - Larger files: `POST /media/presign-upload` -> direct PUT to the R2 S3
 *    endpoint (XHR, progress + cancel) -> `POST /media/confirm-upload` so the
 *    DB is only updated for objects that actually landed.
 *
 * Ground rules:
 *  - presigned URLs are ephemeral: held in local variables only, never
 *    persisted to localStorage/sessionStorage/state that outlives the call.
 *  - the DB stores object KEYS only.
 */
import apiClient from '@/lib/api-client';

export const BACKEND_UPLOAD_MAX = 10 * 1024 * 1024; // 10 MB

export type MediaPurpose = 'cover' | 'video' | 'thumbnail' | 'resource' | 'submission' | 'avatar';

export interface MediaUploadOptions {
  purpose: MediaPurpose;
  courseId?: number;
  lessonId?: number;
  /** Progress 0..100 */
  onProgress?: (percent: number) => void;
  /** Abort the in-flight upload (XHR abort / fetch abort). */
  signal?: AbortSignal;
}

export interface UploadedMedia {
  key: string;
  filename: string;
  size: number;
  content_type: string;
}

export class MediaUploadError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.name = 'MediaUploadError';
    this.status = status;
  }
}

function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  if (typeof window !== 'undefined') {
    const token = localStorage.getItem('token');
    if (token) headers['Authorization'] = `Bearer ${token}`;
  }
  return headers;
}

function apiBase(): string {
  return process.env.NEXT_PUBLIC_API_URL || 'http://localhost:5001/api/v1';
}

/** XHR PUT to a presigned URL with progress + abort support. */
function putWithProgress(
  url: string,
  file: File,
  contentType: string,
  onProgress?: (p: number) => void,
  signal?: AbortSignal
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url, true);
    xhr.setRequestHeader('Content-Type', contentType);

    const onAbort = () => xhr.abort();
    if (signal) {
      if (signal.aborted) {
        reject(new MediaUploadError('Upload cancelled', 0));
        return;
      }
      signal.addEventListener('abort', onAbort);
    }

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && onProgress) {
        onProgress(Math.round((evt.loaded / evt.total) * 100));
      }
    };
    xhr.onload = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve();
      } else {
        reject(
          new MediaUploadError(
            `Direct upload failed (HTTP ${xhr.status})`,
            xhr.status
          )
        );
      }
    };
    xhr.onerror = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      reject(new MediaUploadError('Network error during upload — check your connection and CORS policy', 0));
    };
    xhr.onabort = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      reject(new MediaUploadError('Upload cancelled', 0));
    };
    xhr.send(file);
  });
}

/** POST a file through the backend with progress. */
function postWithProgress(
  path: string,
  formData: FormData,
  onProgress?: (p: number) => void,
  signal?: AbortSignal
): Promise<any> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${apiBase()}${path}`, true);
    const headers = authHeaders();
    Object.entries(headers).forEach(([k, v]) => xhr.setRequestHeader(k, v));

    const onAbort = () => xhr.abort();
    if (signal) {
      if (signal.aborted) {
        reject(new MediaUploadError('Upload cancelled', 0));
        return;
      }
      signal.addEventListener('abort', onAbort);
    }

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && onProgress) {
        onProgress(Math.round((evt.loaded / evt.total) * 100));
      }
    };
    xhr.onload = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      let body: any = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON body */
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve(body);
      } else {
        reject(
          new MediaUploadError(
            body?.message || body?.error || `Upload failed (HTTP ${xhr.status})`,
            xhr.status
          )
        );
      }
    };
    xhr.onerror = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      reject(new MediaUploadError('Network error during upload', 0));
    };
    xhr.onabort = () => {
      if (signal) signal.removeEventListener('abort', onAbort);
      reject(new MediaUploadError('Upload cancelled', 0));
    };
    xhr.send(formData);
  });
}

/** Server-side upload (small files). */
export async function uploadViaBackend(
  file: File,
  opts: MediaUploadOptions
): Promise<UploadedMedia> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  fd.append('purpose', opts.purpose);
  if (opts.courseId) fd.append('course_id', String(opts.courseId));
  if (opts.lessonId) fd.append('lesson_id', String(opts.lessonId));
  const body = await postWithProgress('/media/upload', fd, opts.onProgress, opts.signal);
  return {
    key: body.key,
    filename: body.filename || file.name,
    size: body.size ?? file.size,
    content_type: body.content_type || file.type,
  };
}

/** Presigned direct upload for large files, with confirm step. */
export async function uploadViaPresign(
  file: File,
  opts: MediaUploadOptions
): Promise<UploadedMedia> {
  const presignRes = await apiClient.post('/media/presign-upload', {
    purpose: opts.purpose,
    course_id: opts.courseId,
    lesson_id: opts.lessonId,
    filename: file.name,
    content_type: file.type,
    size: file.size,
  });
  const { key, upload_url, content_type } = presignRes.data;

  // upload_url lives only in this stack frame — never stored.
  await putWithProgress(upload_url, file, content_type, opts.onProgress, opts.signal);

  const confirmRes = await apiClient.post('/media/confirm-upload', {
    purpose: opts.purpose,
    course_id: opts.courseId,
    lesson_id: opts.lessonId,
    key,
    filename: file.name,
  });
  return {
    key: confirmRes.data.key,
    filename: confirmRes.data.filename || file.name,
    size: confirmRes.data.size ?? file.size,
    content_type: confirmRes.data.content_type || content_type,
  };
}

/**
 * Upload a file with automatic strategy selection:
 *  <= 10 MB -> backend POST, larger -> presign + direct PUT.
 */
export async function uploadMedia(
  file: File,
  opts: MediaUploadOptions
): Promise<UploadedMedia> {
  if (!file || file.size === 0) {
    throw new MediaUploadError('Empty file', 400);
  }
  if (file.size <= BACKEND_UPLOAD_MAX) {
    try {
      return await uploadViaBackend(file, opts);
    } catch (err) {
      // Backend may reject oversized-for-backend purposes; fall through to
      // presign only when the backend explicitly says the file is too big.
      if (err instanceof MediaUploadError && err.status === 413) {
        return uploadViaPresign(file, opts);
      }
      throw err;
    }
  }
  return uploadViaPresign(file, opts);
}

/**
 * Update an existing lesson's media: upload each file (lesson already exists,
 * so keys are correctly namespaced) and PUT the resulting keys as JSON —
 * the backend commits first, then deletes replaced objects.
 */
export async function updateLessonWithMedia(
  courseId: number,
  moduleId: number,
  lessonId: number,
  payload: Record<string, unknown>,
  media: {
    video?: File | null;
    thumbnail?: File | null;
    resources?: File[];
  },
  onProgress?: (p: number) => void
): Promise<{ lesson: any; keys: Record<string, string> }> {
  const keys: Record<string, string> = {};
  const resourceEntries: Array<{ key: string; filename: string; size: number; content_type: string }> = [];

  const uploads: Array<Promise<void>> = [];
  if (media.video) {
    uploads.push(
      uploadMedia(media.video, {
        purpose: 'video',
        courseId,
        lessonId,
        onProgress,
      }).then((u) => {
        keys.video_key = u.key;
      })
    );
  }
  if (media.thumbnail) {
    uploads.push(
      uploadMedia(media.thumbnail, { purpose: 'thumbnail', courseId, lessonId }).then((u) => {
        keys.thumbnail_key = u.key;
      })
    );
  }
  for (const f of media.resources || []) {
    uploads.push(
      uploadMedia(f, { purpose: 'resource', courseId, lessonId }).then((u) => {
        resourceEntries.push(u);
      })
    );
  }

  if (uploads.length) await Promise.all(uploads);

  const updatePayload: Record<string, unknown> = { ...payload };
  if (keys.video_key) updatePayload.video_key = keys.video_key;
  if (keys.thumbnail_key) updatePayload.thumbnail_key = keys.thumbnail_key;
  if (resourceEntries.length) updatePayload.resources = resourceEntries;

  const res = await apiClient.put(
    `/instructor/courses/${courseId}/modules/${moduleId}/lessons/${lessonId}`,
    updatePayload
  );
  return { lesson: res.data.lesson, keys };
}

/**
 * Create a course (existing JSON flow untouched) and attach a cover image.
 * Used by the create-course form so `CourseService.createCourse` keeps
 * working exactly as before when no file is selected.
 */
export async function createCourseWithCover(
  payload: Record<string, unknown>,
  coverFile: File | null | undefined,
  onProgress?: (p: number) => void
): Promise<{ course: any; coverKey?: string }> {
  // Same endpoint + response shape as the original CourseService.createCourse:
  // POST /courses returns the course object directly.
  const res = await apiClient.post('/courses', payload);
  const course = res.data;
  if (!coverFile || !course?.id) return { course };

  try {
    const uploaded = await uploadMedia(coverFile, {
      purpose: 'cover',
      courseId: course.id,
      onProgress,
    });
    // Same endpoint as CourseService.updateCourse (PUT /courses/:id),
    // which accepts the additive cover_image_key field.
    await apiClient.put(`/courses/${course.id}`, {
      cover_image_key: uploaded.key,
    });
    course.cover_image_key = uploaded.key;
    return { course, coverKey: uploaded.key };
  } catch (err) {
    // The course exists; surface the cover failure without losing it.
    const message =
      err instanceof MediaUploadError ? err.message : 'Cover image upload failed';
    const e: any = new Error(message);
    e.course = course;
    throw e;
  }
}

/**
 * Create a lesson (existing JSON flow) then attach media. The lesson must
 * exist first so R2 keys can be namespaced under it; media is uploaded and
 * PUT back via the existing update endpoint (keys only — additive fields).
 */
export async function createLessonWithMedia(
  courseId: number,
  moduleId: number,
  payload: Record<string, unknown>,
  media: {
    video?: File | null;
    thumbnail?: File | null;
    resources?: File[];
  },
  onProgress?: (p: number) => void
): Promise<{ lesson: any; keys: Record<string, string> }> {
  const res = await apiClient.post(
    `/instructor/courses/${courseId}/modules/${moduleId}/lessons`,
    {
      ...payload,
      // Video arrives right after this create (large files can't ride along
      // in JSON) — tells the backend content_data may stay empty.
      ...(media.video && !payload.content_data
        ? { media_pending: true, content_data: '' }
        : {}),
    }
  );
  const lesson = res.data.lesson;
  const keys: Record<string, string> = {};
  const resourceEntries: Array<{ key: string; filename: string; size: number; content_type: string }> = [];

  if (!lesson?.id) return { lesson, keys };

  const uploads: Array<Promise<void>> = [];
  if (media.video) {
    uploads.push(
      uploadMedia(media.video, {
        purpose: 'video',
        courseId,
        lessonId: lesson.id,
        onProgress,
      }).then((u) => {
        keys.video_key = u.key;
      })
    );
  }
  if (media.thumbnail) {
    uploads.push(
      uploadMedia(media.thumbnail, {
        purpose: 'thumbnail',
        courseId,
        lessonId: lesson.id,
      }).then((u) => {
        keys.thumbnail_key = u.key;
      })
    );
  }
  for (const f of media.resources || []) {
    uploads.push(
      uploadMedia(f, {
        purpose: 'resource',
        courseId,
        lessonId: lesson.id,
      }).then((u) => {
        resourceEntries.push(u);
      })
    );
  }

  try {
    if (uploads.length) await Promise.all(uploads);
  } catch (err) {
    const message =
      err instanceof MediaUploadError ? err.message : 'Lesson media upload failed';
    const e: any = new Error(message);
    e.lesson = lesson;
    throw e;
  }

  if (Object.keys(keys).length || resourceEntries.length) {
    const updatePayload: Record<string, unknown> = {};
    if (keys.video_key) updatePayload.video_key = keys.video_key;
    if (keys.thumbnail_key) updatePayload.thumbnail_key = keys.thumbnail_key;
    if (resourceEntries.length) updatePayload.resources = resourceEntries;
    await apiClient.put(
      `/instructor/courses/${courseId}/modules/${moduleId}/lessons/${lesson.id}`,
      updatePayload
    );
  }
  return { lesson, keys };
}
