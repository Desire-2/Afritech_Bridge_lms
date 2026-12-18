# Phase 1 — Discovery Report: R2-backed File & Video Uploads

Read-only survey of the repository before any implementation. No code was changed.
Repo root: `/root/My_project/AfriTech_Bridge/Afritech_Bridge_lms` (Flask backend in `backend/`, Next.js 16 frontend in `frontend/`).

---

## a) Media touchpoint inventory

### A1. Existing file-upload endpoints (backend)

| # | Location | Route | What it does today | Caller |
|---|---|---|---|---|
| U1 | `backend/src/routes/file_upload_routes.py:635-754` | `POST /api/v1/uploads/file` | Generic upload. Google Drive if `FILE_STORAGE_PROVIDER` set (it is not configured in this checkout — env keys absent), else **returns a mock `/uploads/<path>` URL without writing the file**. | Frontend `FileUploadService` fallback |
| U2 | `file_upload_routes.py:82-453` | `POST /api/v1/uploads/assignments/<id>/submit-with-files` (+ resubmit, project) | JSON only — stores file *metadata* arrays in `AssignmentSubmission.file_url`. Bytes uploaded separately via U1. | `EnhancedAssignmentPanel.tsx` |
| U3 | `backend/src/routes/application_routes.py:5226-5328` | `POST /api/v1/applications/<id>/upload-payment-screenshot` | **Local disk** `backend/uploads/payment_screenshots/`, stores `/uploads/...` URL — **no route serves `/uploads/`**, so the URL is dead. | `ScreenshotUpload.tsx` |
| U4 | `application_routes.py:5521-5662` | `POST /api/v1/applications/<id>/upload-payment-slip` | Google Drive → **base64 data-URL in DB** fallback. | `CourseApplicationForm.tsx` |
| U5 | `backend/src/routes/course_routes.py:1854-1971` | `POST /api/v1/enrollments/<id>/upload-payment-slip` | **base64 in DB** (`enrollments.payment_slip_url`). | `PaymentModal.tsx` |
| U6/U7 | `backend/src/blueprints/internships/routes.py:155-330`, `internships/utils.py:151-181` | `POST /api/v1/internships/apply` | Local disk `backend/uploads/internship_cvs/<uuid>/` (real files committed on disk). | Public applicants |
| U8 | `internships/routes.py:3026-3104` | `POST /api/v1/internships/intern/tasks/<id>/submit` | Local disk `src/uploads/intern_submissions/`. | Interns |
| U9 | `backend/src/routes/excel_grading_routes.py:842-899` | `POST /api/v1/excel-grading/preview` | In-memory only, never persisted. | Instructors |

Frontend upload layer: `frontend/src/services/file-upload.service.ts` (821 lines) → `POST /api/upload` (Next.js route `frontend/src/app/api/upload/route.ts`, proxies to Drive / Vercel Blob / **writes to `public/uploads/`**). Progress events are fake (0% then 100%). No presign/chunked upload anywhere (grep `presign|signed_url|direct-upload` → 0 hits).

### A2. Course creation / edit / lesson creation flows

| Flow | Backend | Frontend | Media today |
|---|---|---|---|
| Instructor create course | `POST /api/v1/instructor/courses` — `backend/src/routes/course_creation_routes.py:112-188`, **JSON only** | `frontend/src/app/instructor/courses/create/page.tsx` (form L517, submit L284-326) | File input L599-616 pre-uploads via `FileUploadService` → returns URL → sent as `thumbnail_url` **string** in JSON |
| Instructor edit course | `PUT /api/v1/instructor/courses/<id>` — `course_creation_routes.py:190-247` (JSON; handles `thumbnail_url` at L211) | `components/instructor/course-creation/CourseOverview.tsx` (file input L218-234) | same pre-upload → URL string |
| Admin create/edit course | `POST/PUT /api/v1/admin/courses[/<id>]` — `admin_routes.py:908-952` (JSON; writes non-existent `category_id`) | `components/admin/CourseManagement/CourseForm.tsx` (file input L340-357) | pre-upload → `thumbnail_url` |
| Legacy course edit | `PUT /api/v1/courses/<id>` — `course_routes.py:583-748` (JSON, does **not** handle `thumbnail_url`) | `CourseSettings.tsx` (raw fetch) | none |
| Create lesson | `POST /api/v1/instructor/courses/<cid>/modules/<mid>/lessons` — `course_creation_routes.py:474-536`, **JSON** (`title, content_type, content_data, …`) | `ModuleManagement.tsx` (`handleCreateLesson` L676-706) | video = URL string typed into textarea (L293-301); images = **base64 inlined into `content_data`** (`handleImageUpload` L135-202, TODO comment at L156); same base64 pattern in `MixedContentBuilder.tsx` L479-561 and `EnhancedMarkdownEditor.tsx` L343-457 |
| Update lesson | `PUT .../lessons/<lid>` — `course_creation_routes.py:538-579`; legacy `PUT /api/v1/lessons/<id>` — `course_routes.py:1483-1505` | `ModuleManagement.tsx` L708-734 | same |
| Legacy create lesson | `POST /api/v1/modules/<id>/lessons` — `course_routes.py:1421-1448` | (unused by current UI) | none |

**No create/edit endpoint accepts multipart today** — all `request.get_json()`. There is no cover-image upload endpoint at all.

### A3. Progress / journey / video / resume / completion / enrollment surfaces

There is **no `learning_journey` or `learning_progress` endpoint/table** (repo-wide grep → 0 hits except a badge-category string at `student_routes.py:1600`). The functional equivalents:

| Surface | Endpoint(s) | File |
|---|---|---|
| Progress write (incl. video fields) | `POST /api/v1/student/lessons/<id>/progress` | `backend/src/routes/student_routes.py:286-490` — writes `lesson_completions` (monotonic max), auto-completes at score ≥ 80, recomputes `enrollments.progress` |
| Progress read (per lesson) | `GET /api/v1/student/lessons/<id>/progress` | `student_routes.py:547-619` — does **not** return `video_current_time` |
| Lesson complete | `POST /api/v1/student/lessons/<id>/complete` | `student_routes.py:622-837` |
| Course progress rollup | `GET /api/v1/student/learning/<course_id>/progress` | `student_routes.py:208-283` |
| Learning "journey" (continue/current lesson) | `GET /api/v1/student/learning/continue-learning`, `/courses/<id>`, `/next-lessons` | `backend/src/routes/learning_routes.py:162-304, 306-524`; `backend/src/services/dashboard_service.py:61-131, 591-673` |
| Progress analytics | `GET /api/v1/student/progress[...]` | `backend/src/routes/progress_routes.py` |
| Enrollment check | `GET /api/v1/enrollments/check/<id>` | `course_routes.py:1732-1758` |
| Enrollment gate (cohort+payment) | `_check_enrollment_access()` | `learning_routes.py:39-86` → `WaitlistService.is_enrollment_access_allowed()` (`waitlist_service.py:409-481`) |
| Frontend progress persistence | `useProgressTracking.ts` — POST every 10 s + `beforeunload`/`visibilitychange` with `keepalive` | payload `{reading_progress, engagement_score, scroll_progress, time_spent, video_progress, video_current_time, video_duration, video_completed, auto_saved}` (L580-612) |
| Progress pages | `/student/progress`, `/student/courses/myprogress[/<id>]`, `/student/mylearning` | `frontend/src/app/student/...`, components `ProgressAnalytics.tsx`, `ProgressTracker.tsx` |

**Video watch data is persisted but unused for completion:** `lesson_completions.video_*` columns exist and are written, but `calculate_lesson_score()` and every completion rule ignore them; the client self-declares `video_completed` and the server never verifies it. There is no server-side heartbeat/idempotent upsert today — writes are max() monotonic on a single row (unique `(student_id, lesson_id)`), which is already effectively an upsert.

### B4. Video players (frontend) — 4 divergent implementations

| # | Component | `src` source | Status |
|---|---|---|---|
| **A** | `frontend/src/app/(learn)/learn/[id]/components/content/VideoPlayer.tsx` (L1-371) | prop `videoUrl` ← `lesson.content_data` (via `LessonContent.tsx` → `ContentRichPreview.tsx` L95-121 → player; mixed content via `MixedContentRenderer.tsx` L206-213) | **LIVE** — route `/learn/[id]`. YouTube/Vimeo/direct-file 3-in-1; 90% gating text at L361; progress via `onProgress`/`onComplete` props |
| B | `components/student/LearningInterface.tsx` (L48-355, `<video>` L142) | `currentLesson.video_url` | **Orphaned** — imported by nothing |
| C | `components/student/InteractiveContentViewer.tsx` → `EnhancedVideoPlayer` (L92-397) | `content.url` | **Orphaned** — chain `EnhancedLearningInterface` also imported by nothing |
| D | `components/FilePreview.tsx` (L161-171) | `file.file_url` | Live — submission preview in grading pages |

Also: no `react-player`/`hls.js` in `package.json`; iframes for PDF/Drive in `ContentRichPreview.tsx` L41-66, `FileViewer.tsx`.
Routing caveat: only `/learn/[id]` exists; links pointing to `/student/learn/${courseId}` are dead routes.

### B5. DB columns with url/path/file/video/thumbnail/attachment/media

| Model (file:lines) | Column | Type | Holds today |
|---|---|---|---|
| `Course` (`course_models.py:54`) | `thumbnail_url` | String(500) NULL | external/relative URL |
| `Lesson` (`course_models.py:857-858`) | `content_type`, `content_data` | String(50) / Text NOT NULL | `content_data` = rich text **or video URL** or JSON of mixed content |
| `User` (`user_models.py:47`) | `profile_picture_url` | String(255) | URL string only, no upload |
| `LessonCompletion` (`student_models.py:19-46`) | `video_progress`, `video_current_time`, `video_duration`, `video_completed`, `video_watch_count`, `video_last_watched`, `mixed_video_progress`, `assignment_file_url` | Float/Bool/Text/String | watch/resume state + assignment URL |
| `Enrollment` (`course_models.py:922-923`) | `payment_slip_url`, `payment_slip_filename` | Text / String(255) | base64 data-URL |
| `CourseApplication` (`course_application.py:116`) | `payment_slip_url` | Text | Drive URL or base64 |
| `AssignmentSubmission` (`course_models.py:1249`) | `file_url` | Text | JSON array of `{filename,url,size}` |
| `ProjectSubmission` (`course_models.py:1514-1515`) | `file_path`, `file_name` | String | path/URL |
| `InternshipApplication` (`internship_models.py:141`) | `cv_file_path` | String(500) | local path |
| `ExcelGradingResult.file_id`, `FileComment/FileAnalysis.file_id` | String(255) | Google Drive ID |
| `Badge.icon_url` (`student_models.py:575`) | String(255) | URL |

### B6. Existing storage abstractions / S3 code

- **Google Drive is the only real abstraction**: `backend/src/utils/google_drive_service.py` (class `GoogleDriveService`, singleton at L514; `upload_file` L206-295). Env keys (`GOOGLE_SERVICE_ACCOUNT_JSON` etc.) are **absent from `.env`/`.env.example`** → `is_configured=False`, all callers silently fall back.
- Local-disk helper: `internships/utils.py:151-181 save_cv_file()`; otherwise inline `file.save()`.
- Validation: `StudentValidators.validate_file_upload` (`validators.py:319+`, metadata-only, 50 MB).
- **No boto3 / S3 / R2 / Cloudinary / GCS code anywhere.** `boto3` not in `requirements.txt`. Cloudinary appears only as commented placeholders in `frontend/.env.example`. → The storage module is greenfield; nothing to duplicate.

---

## b) Data model (current schema)

DB: SQLAlchemy 2.0 / Flask-SQLAlchemy 3.1; URI `DATABASE_URL` (Postgres prod) else dev SQLite `backend/instance/afritec_lms_db.db`. Schema evolution: `db.create_all()` on boot (`main.py:403`) + inline `_auto_migrate_missing_columns()` (`main.py:367-400`) + `sync_production_schema.py` in `build.sh`; Alembic revisions exist in `backend/migrations/versions/` (11 revs) but the build path does not run them.

**`courses`** (`course_models.py:7-393`): `id` PK · `title` String(255) UNIQUE NOT NULL · `description` Text NOT NULL · `instructor_id` FK NOT NULL · `is_published` Bool NOT NULL default false · `thumbnail_url` String(500) NULL · `difficulty_level` String(20) NULL · payment/cohort blocks (see report) · timestamps. No index beyond title unique.

**`lessons`** (`course_models.py:853-885`): `id` PK · `title` String(255) NOT NULL · `content_type` String(50) NOT NULL (`text|video|pdf|mixed`) · `content_data` Text NOT NULL · `description`, `learning_objectives` Text NULL · `module_id` FK NOT NULL · `order` Int default 0 · `duration_minutes` Int NULL · `is_published` Bool default false · timestamps. **No index, no unique constraint.**

**`enrollments`** (`course_models.py:887-1027`): `id` PK · `student_id` FK NOT NULL · `course_id` FK NOT NULL · `enrollment_date` · `progress` Float default 0.0 (0–1) · `completed_at` NULL · `status` String(20) default `'active'` · payment block (`payment_status`, `payment_verified`, `payment_slip_url` Text, …) · **UNIQUE `(student_id, course_id, application_window_id)`**.

**`lesson_completions`** (`student_models.py:8-63`) — the current video/resume store: `id` PK · `student_id` FK · `lesson_id` FK · `completed_at` · `time_spent` Int default 0 · `completed` Bool default false · `reading_progress`/`engagement_score`/`scroll_progress` Float default 0 · **`video_progress` Float default 0 (0–100)** · score components + `lesson_score` Float default 0 · **`video_current_time`, `video_duration` Float default 0 · `video_completed` Bool default false · `video_watch_count` Int · `video_last_watched` DateTime · `playback_speed` Float default 1.0 · `mixed_video_progress` Text (JSON)** · assignment fields incl. `assignment_file_url` · **UNIQUE `(student_id, lesson_id)`**.

**Other rollups:** `user_progress` (UNIQUE `(user_id, course_id)`, `completion_percentage` Float, `current_lesson_id` FK — column exists but live code never sets it), `module_progress` (UNIQUE `(student_id, module_id, enrollment_id)`, `cumulative_score`, `status`), `module_completion` (UNIQUE `(user_id, module_id)`), `learning_analytics` (rollup, `last_calculated`, refreshed only when >6 h stale).

**Duplicated progress counters (risk):** `enrollments.progress` is written by ≥8 code paths with ≥3 different formulas (lesson-ratio `student_routes.py:402,749`, module-ratio `:1533`, forced 1.0 `:1742`, unlock service L944, cert service, admin routes); `user_progress.completion_percentage` is a parallel counter. Unit mismatch: 0–1 internally, ×100 on some endpoints.

---

## c) API contract (media-relevant endpoints)

| Endpoint | Req → Resp | Frontend caller |
|---|---|---|
| `POST /api/v1/instructor/courses` | JSON `{title, description, thumbnail_url?, …}` → `201 {message, course}` | `CourseService.createCourse` (`course.service.ts:64-71`) ← create page L311 |
| `PUT /api/v1/instructor/courses/<id>` | JSON partial → `{message, course}` | `course-creation.service.ts:40-47` ← `CourseOverview.tsx` |
| `POST /api/v1/instructor/courses/<cid>/modules/<mid>/lessons` | JSON `{title, content_type, content_data, …}` → `201 {message, lesson}` | `course-creation.service.ts:106-140` ← `ModuleManagement.tsx` |
| `PUT .../lessons/<lid>` | JSON partial → `{message, lesson}` | same |
| `POST /api/v1/uploads/file` | multipart → `{success, data:{url, download_url, file_id}}` or fake local path | `FileUploadService.uploadFile` ← 3 course thumbnails + assignment panels |
| `POST /api/upload` (Next) | multipart → `{url}` (proxy/Drive/blob/local) | `file-upload.service.ts:140-235` |
| `GET /api/v1/lessons/<id>` / `GET /api/v1/modules/<id>/lessons` | → `lesson.to_dict()` incl. raw `content_data` URL — **no enrollment check** (`course_routes.py:1450-1481`) | learn page / lesson editor |
| `GET /api/v1/student/learning/courses/<id>` | gated (enrollment+access) → `modules[].lessons[]` incl. raw `content_data` (`learning_routes.py:306-524`) | `/learn/[id]` page |
| `POST /api/v1/student/lessons/<id>/progress` | JSON `{reading_progress,…,video_progress, video_current_time, video_duration, video_completed, auto_saved}` → `{message, progress{…}, auto_completed, completion_threshold, score_breakdown, …}` (`student_routes.py:286-490`) | `useProgressTracking.ts:580`, `studentApi.ts:473-481` |
| `GET /api/v1/student/lessons/<id>/progress` | → `{lesson_id, progress{reading,engagement,scroll,time_spent,completed,lesson_score,…}}` — **no video fields** | `studentApi.ts:484-487` |
| `GET /api/v1/enrollments/check/<id>` | → `{enrolled, enrollment_id, progress, course_score}` (200 either way) | course pages |
| `GET /api/v1/student/learning/<id>/progress` | → `{course, overall_progress, modules[{lessons[…]}]}` | `StudentService.getCourseProgress` |

No endpoint currently returns or accepts object keys, presigned URLs, or multipart course/lesson media.

---

## d) Risk list — what breaks (or already is broken) if media moves to R2

1. **No serving route for `/uploads/...`** — `CourseApplication.payment_slip_url` and the U1 fallback already store URLs nothing serves. Moving course media to R2 does not break these but they must not be used as a pattern.
2. **Raw `content_data` URLs are shipped without enrollment checks** (`course_routes.py:1450-1481`). If instructors paste R2 presigned URLs into `content_data`, they will expire in `content_data` forever → broken players. Design decision needed: R2 keys live in new `*_key` columns; `content_data` keeps working for external URLs (YouTube/Vimeo) — **additive**.
3. **Base64-in-DB payment slips** (`enrollments.payment_slip_url`, `course_applications.payment_slip_url`) — conflict with ground rule "never store URL in DB"? These are existing patterns; per ground rules we **report, not rewrite**.
4. **`FileUploadService` fake progress (0→100%)** and the `/api/upload` local-disk fallback — new upload UI must not reuse these; add a new path.
5. **Frontend thumbnail flows pre-upload before submit** — if the create-course call then fails, the object is orphaned. New flow needs compensating delete (Phase 3 orphan safety).
6. **4 divergent players (2 dead)** — consolidation behind one shared component required; dead ones should be left untouched (additive rule) or adapted, not deleted without approval.
7. **Docker/CI/volumes:** no Docker files found; `.github/` has no CI workflows. `.gitignore` does not ignore `backend/uploads/` — real CV/PDF files are committed (repo hygiene issue, out of scope).
8. **Tests:** only 3 pytest files, none covering courses/lessons/progress/media; no `conftest.py`, no pytest.ini. New tests must ship their own fixtures. No frontend test runner at all.
9. **`next.config.ts` has `typescript.ignoreBuildErrors: true`** — type errors in new upload code will not be caught by `next build`.
10. **No global Flask `errorhandler`s** — a new `StorageError` handler must be registered explicitly (additive).
11. **`build.sh` references a missing migration script** and prod schema sync is reflect-and-ALTER, not Alembic — new columns will be picked up by `sync_production_schema.py` automatically (it adds missing columns), but we still ship proper Alembic revisions with rollback per ground rules.
12. **Mobile Safari / CORS:** presigned GETs are cross-origin from the app origin → bucket CORS must expose `Content-Range`/`Accept-Ranges` or seeking breaks (Phase 4 doc).
13. **`video_completed` is client-asserted today** and `video_*` is excluded from scoring — Phase 5 must keep the old endpoint working while adding the new heartbeat path.

---

## e) Open questions (need answers before implementing)

1. **Max video size:** no existing limit for lesson video (assignment default is 10 MB, project 50 MB, generic upload 50 MB). Task proposes **2 GB** — confirm? (Presigned PUT + browser upload for >10 MB.)
2. **Two course-creation UIs + two lesson endpoints exist** (instructor `/instructor/courses/...` and legacy `/courses/...` + admin). Which is canonical for media wiring? My default: wire the **instructor** flows (`course_creation_routes.py`) + keep legacy untouched; admin `CourseForm` gets the same upload widget targeting the same endpoints where possible.
3. **Learning journey** doesn't exist under that name — I'll treat `GET /student/learning/continue-learning` + `/courses/<id>` + `/learn/[id]` page as "learning journey", `GET /student/learning/<id>/progress` + progress pages as "learning progress". Confirm.
4. **Existing video watch data** in `lesson_completions.video_*` — backfill into the new `video_progress` table (Phase 5), or start empty and keep old columns readable? Default: **backfill** `position_seconds`/`duration_seconds`/`percent_complete` from `video_current_time`/`video_duration`/`video_progress` and verify row counts before/after.
5. **Completion rule change:** today lesson completion is score ≥ 80 reading/engagement (video ignored). Phase 5 requires a90%-watch completion constant for video lessons. Should watch-based completion **auto-mark** `lesson_completions.completed` for `content_type='video'` lessons, or only drive the new per-lesson state shown in journey/progress? Default: mark completion via the same single constant, without touching the scoring formulas.
6. **Submissions purpose in `presign-upload`** (`submissions/{course_id}/{user_id}/...`) — existing submission uploads go through Google Drive/local. Should R2 replace that now, or is `submission` purpose only validated/signed but not yet consumed? Default: implement signing + confirm, leave existing submission paths working.
7. **`R2_ACCOUNT_ID`** value must come from env — confirm bucket name is exactly `lms` and the production app origin for the CORS doc (placeholder `https://<your-production-origin>` otherwise).
8. **Presigned URL TTL default when lesson duration unknown:** task says default 4 h — confirm acceptable (vs always 24 h).
9. **Deletion of media on course/lesson delete (Phase 6)** currently has manual cascade cleanup in `course_creation_routes.py:397-468, 605-692` — will hook R2 prefix deletion after commit. Confirm no soft-delete requirement exists (none found).

---

## Conflicts with ground rules found (reported, not rewritten)

- `enrollments.payment_slip_url` and `course_applications.payment_slip_url` store **base64 blobs / URLs in DB** (existing pattern, U4/U5).
- U1 returns a **URL for a file never written** (`file_upload_routes.py:730-747`).
- Google Drive uploads are made **public-to-anyone-with-link** (`application_routes.py:5616-5620`).
- `GET /api/v1/lessons/<id>` exposes raw media URLs **without enrollment authorization** (`course_routes.py:1450-1481`).
- Several500 responses leak `str(e)` (e.g. `course_creation_routes.py:188,247,536`).

None of these are touched by Phases 2–3; they are logged here per the ground rules.
