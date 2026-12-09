import { API_BASE_URL } from '@/lib/api-base';
/**
 * AI Agent Service for Afritec Bridge LMS Frontend
 * Integrates with Gemini API and backend AI agent endpoints
 */

import apiClient from '@/lib/api-client';
import axios from 'axios';

// Create a special client for AI requests with longer timeout
const aiApiClient = axios.create({
  baseURL: API_BASE_URL || 'http://localhost:5001/api/v1',
  timeout: 120000, // 120 seconds (2 minutes) for AI generation
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add auth token interceptor
aiApiClient.interceptors.request.use(
  (config) => {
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

export interface CourseOutlineRequest {
  topic: string;
  target_audience?: string;
  learning_objectives?: string;
  temperature?: number;
}

export interface ModuleContentRequest {
  course_id: number;
  module_title?: string;
  temperature?: number;
}

export interface MultipleModulesRequest {
  course_id: number;
  num_modules?: number;
  temperature?: number;
}

export interface MultipleLessonsRequest {
  course_id: number;
  module_id: number;
  num_lessons?: number;
  temperature?: number;
}

export interface LessonContentRequest {
  course_id: number;
  module_id: number;
  lesson_title?: string;
  lesson_description?: string;
  temperature?: number;
}

export interface QuizQuestionsRequest {
  course_id: number;
  module_id: number;
  lesson_id?: number;
  num_questions?: number;
  question_types?: string[];
  temperature?: number;
}

export interface AssignmentRequest {
  course_id: number;
  module_id: number;
}

export interface FinalProjectRequest {
  course_id: number;
}

export interface EnhanceContentRequest {
  content_type: string;
  current_content: string;
  enhancement_type?: 'improve' | 'expand' | 'simplify' | 'add_examples';
  course_id?: number;
  course_title?: string;
  module_title?: string;
  lesson_title?: string;
}

export interface QuizFromContentRequest {
  course_id: number;
  content_type: 'lesson' | 'module';
  lesson_id?: number;
  module_id?: number;
  num_questions?: number;
  difficulty?: 'easy' | 'medium' | 'hard' | 'mixed';
}

export interface AssignmentFromContentRequest {
  course_id: number;
  content_type: 'lesson' | 'module';
  lesson_id?: number;
  module_id?: number;
  assignment_type?: 'practical' | 'theoretical' | 'project' | 'mixed';
}

export interface ProjectFromContentRequest {
  course_id: number;
  module_id?: number;
}

export interface AIResponse<T = any> {
  success: boolean;
  data?: T;
  message?: string;
  error?: string;
  metadata?: {
    timestamp: string;
    generation_time: number | null;
    cached: boolean;
    provider_used: string | null;
    session_id?: string;
    content_quality_score?: number | null;
  };
  status?: 'success' | 'partial_success' | 'error';
}

// Progress tracking interface
export interface GenerationProgress {
  session_id: string;
  progress: number;
  stage: string;
  estimated_remaining: number;
  can_cancel: boolean;
}

// Background task interfaces
export interface BackgroundTaskResponse {
  success: boolean;
  background: boolean;
  task_id: string;
  status: string;
  message: string;
}

export interface RateLimitInfo {
  is_waiting: boolean;
  wait_duration_seconds: number;
  wait_remaining_seconds: number;
  provider: string;
  attempt: number;
  step_label?: string;
}

export interface ProviderStats {
  primary_provider: string;
  is_cooling_down: boolean;
  cooldown_remaining_seconds: number;
  requests_this_minute: number;
  rpm_limit: number;
  failure_count: number;
  all_providers: {
    name: string;
    is_cooling_down: boolean;
    cooldown_remaining_seconds: number;
    requests_this_minute: number;
    rpm_limit: number;
    failure_count: number;
  }[];
}


export interface TaskStatus {
  task_id: string;
  task_type: string;
  status: 'pending' | 'in_progress' | 'completed' | 'failed' | 'cancelled' | 'rate_limited';
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  progress: number;
  current_step: number;
  total_steps: number;
  current_step_description: string;
  /** Batch phase: 'outlines' = planning all items, 'content' = generating full content */
  batch_phase?: 'outlines' | 'content' | null;
  /** Total count of items being generated in batch mode */
  batch_total_items?: number;
  /** Index of current item being processed in batch content phase */
  batch_current_item?: number;
  steps: {
    step_number: number;
    total_steps: number;
    description: string;
    status: string;
    started_at: string | null;
    completed_at: string | null;
  }[];
  error: string | null;
  rate_limit_info?: RateLimitInfo;
}

export interface TaskProgressCallback {
  (status: TaskStatus): void;
}

// Quality assessment interface
export interface QualityAssessment {
  overall_score: number;
  is_valid: boolean;
  quality_breakdown: {
    [aspect: string]: {
      score: number;
      feedback: string;
      suggestions: string[];
    };
  };
  critical_issues: string[];
  warnings: string[];
  suggestions: string[];
}

class AIAgentService {
  private progressCallbacks: Map<string, (progress: GenerationProgress) => void> = new Map();
  
  /**
   * Check AI agent service health and configuration
   */
  async healthCheck(): Promise<{
    status: string;
    api_configured: boolean;
    provider_stats?: ProviderStats;
    active_provider?: string;
    active_model?: string;
    message: string;
  }> {
    try {
      const response = await aiApiClient.get('/ai-agent/health');
      return response.data;
    } catch (error: any) {
      console.error('Health check failed:', error);
      return {
        status: 'error',
        api_configured: false,
        message: error.response?.data?.message || 'Health check failed'
      };
    }
  }
  
  /**
   * Track generation progress for long-running operations
   */
  async trackProgress(sessionId: string, onProgress: (progress: GenerationProgress) => void): Promise<void> {
    this.progressCallbacks.set(sessionId, onProgress);
    
    const pollProgress = async () => {
      try {
        const response = await aiApiClient.get(`/ai-agent/progress/${sessionId}`);
        // The API responds with { success, data } — unwrap before using it
        const payload = response.data ?? {};
        const progress: GenerationProgress = payload.data ?? payload;
        
        if (typeof progress?.progress !== 'number') {
          this.progressCallbacks.delete(sessionId);
          return;
        }

        onProgress(progress);
        
        // Continue polling if not complete
        if (progress.progress < 100) {
          setTimeout(pollProgress, 1000); // Poll every second
        } else {
          this.progressCallbacks.delete(sessionId);
        }
      } catch (error) {
        console.error('Progress tracking error:', error);
        this.progressCallbacks.delete(sessionId);
      }
    };
    
    pollProgress();
  }
  
  /**
   * Cancel ongoing generation
   */
  async cancelGeneration(sessionId: string): Promise<void> {
    try {
      await aiApiClient.delete(`/ai-agent/cancel-session/${sessionId}`);
      this.progressCallbacks.delete(sessionId);
    } catch (error) {
      console.error('Cancel generation failed:', error);
    }
  }

  // =====================================================
  // BACKGROUND TASK MANAGEMENT
  // =====================================================

  /**
   * Submit a request to run in background mode.
   * Sends { ...requestData, background: true } and returns the task_id.
   */
  async submitBackground(endpoint: string, requestData: any): Promise<BackgroundTaskResponse> {
    const response = await aiApiClient.post(endpoint, {
      ...requestData,
      background: true,
    });
    return response.data;
  }

  /**
   * Poll task status until completion, failure, or cancellation.
   * Calls onProgress on each poll so the UI can update step-by-step.
   * Returns the final AIResponse result.
   */
  async pollUntilComplete(
    taskId: string,
    onProgress?: TaskProgressCallback,
    pollIntervalMs: number = 3000,
  ): Promise<AIResponse> {
    return new Promise((resolve, reject) => {
      const startedAt = Date.now();
      // Deep/chapter generation can run for 20+ minutes (multi-step with
      // inter-step delays) — a 10 minute cap aborted polling while the task
      // was still running and auto-saving on the server.
      const maxPollMs = 30 * 60 * 1000;
      let consecutiveFailures = 0;

      const poll = async () => {
        if (Date.now() - startedAt > maxPollMs) {
          reject(new Error('AI generation is taking longer than expected. Check your dashboard shortly — the result will be saved automatically.'));
          return;
        }
        try {
          const resp = await aiApiClient.get(`/ai-agent/task/${taskId}/status`);
          consecutiveFailures = 0;
          const status: TaskStatus = resp.data?.data;

          if (!status) {
            reject(new Error('Task not found'));
            return;
          }

          // Report progress
          if (onProgress) {
            onProgress(status);
          }

          if (status.status === 'completed') {
            // Fetch the full result
            try {
              const resultResp = await aiApiClient.get(`/ai-agent/task/${taskId}/result`);
              resolve(resultResp.data);
            } catch (resultError: any) {
              const resultMsg = typeof resultError?.response?.data?.message === 'string'
                ? resultError.response.data.message
                : 'Task completed but the result could not be fetched. Please try again.';
              resolve({ success: false, status: 'error', message: resultMsg });
            }
            return;
          }

          if (status.status === 'failed') {
            resolve({
              success: false,
              status: 'error',
              message: status.error || 'Task failed',
            });
            return;
          }

          if (status.status === 'cancelled') {
            resolve({
              success: false,
              status: 'error',
              message: 'Task was cancelled',
            });
            return;
          }

          // Rate limited — poll faster for countdown updates
          if (status.status === 'rate_limited') {
            setTimeout(poll, 1000); // Poll every 1s to update countdown
            return;
          }

          // Still running — poll again
          setTimeout(poll, pollIntervalMs);
        } catch (error: any) {
          consecutiveFailures += 1;
          const failureStatus = error.response?.status;
          const failureMsg = typeof error.response?.data?.message === 'string'
            ? error.response.data.message
            : '';

          // Auth/permission problems won't fix themselves — fail fast with the real reason
          if (failureStatus === 401 || failureStatus === 403) {
            reject(new Error(failureMsg || 'You are not allowed to view this generation task. Sign in again and retry.'));
            return;
          }

          // The server has no record of this task (restart / different worker) —
          // retry once to absorb a benign race, then give up with a clear message.
          if (failureStatus === 404 && consecutiveFailures >= 2) {
            reject(new Error(failureMsg || 'Generation task not found. It may have expired — please try again.'));
            return;
          }

          // Network/server hiccups — retry a few times, but never spin forever
          if (consecutiveFailures >= 8) {
            reject(new Error(failureMsg || error.message || 'Lost connection to the generation server.'));
            return;
          }

          console.error('Poll error:', error);
          setTimeout(poll, pollIntervalMs * 2);
        }
      };

      poll();
    });
  }

  /**
   * Cancel a background task
   */
  async cancelTask(taskId: string): Promise<void> {
    try {
      await aiApiClient.post(`/ai-agent/task/${taskId}/cancel`);
    } catch (error) {
      console.error('Cancel task failed:', error);
    }
  }

  /**
   * Get all active tasks for the current user
   */
  async getActiveTasks(): Promise<TaskStatus[]> {
    try {
      const response = await aiApiClient.get('/ai-agent/task/active');
      return response.data?.data || [];
    } catch {
      return [];
    }
  }

  /**
   * Run a generation request in background mode with polling.
   * This is the core method — all generation methods delegate to it.
   * 
   * 1. POSTs to the endpoint with background: true → gets task_id
   * 2. Polls /task/{id}/status every 3s
   * 3. Calls onProgress with step-by-step updates
   * 4. Returns the final AIResponse when done
   */
  private async runInBackground(
    endpoint: string,
    requestData: any,
    onProgress?: TaskProgressCallback,
    onTaskStart?: (taskId: string) => void,
  ): Promise<AIResponse & { task_id?: string }> {
    try {
      // Step 1: Submit as background task
      const taskResponse = await this.submitBackground(endpoint, requestData);

      if (!taskResponse.task_id) {
        // Server didn't return a task_id — fall through (shouldn't happen)
        throw new Error('No task_id returned from server');
      }

      // Expose the task id immediately so the UI can offer cancel while polling
      if (onTaskStart) {
        try {
          onTaskStart(taskResponse.task_id);
        } catch (callbackError) {
          console.error('onTaskStart callback failed:', callbackError);
        }
      }

      // Step 2: Poll until complete
      const result = await this.pollUntilComplete(
        taskResponse.task_id,
        onProgress,
      );

      return { ...result, task_id: taskResponse.task_id };
    } catch (error: any) {
      console.error(`Background generation failed for ${endpoint}:`, error);
      return {
        success: false,
        message: error.response?.data?.message || error.message || 'Background generation failed',
        error: error.message,
      };
    }
  }

  /**
   * Fire-and-forget: submit a background task and return the task_id immediately
   * without polling. The backend auto-saves the result and creates a notification
   * when done. Use this when the user wants to navigate away while AI works.
   *
   * Returns the task_id so the caller can optionally cancel it later.
   */
  async submitAndForget(
    endpoint: string,
    requestData: any,
  ): Promise<{ task_id: string; message: string }> {
    const resp = await this.submitBackground(endpoint, requestData);
    return {
      task_id: resp.task_id || '',
      message: resp.message || 'Task submitted',
    };
  }

  // =====================================================
  // GENERATION METHODS (all use background mode)
  // =====================================================

  /**
   * Generate course outline using AI (background)
   */
  async generateCourseOutline(
    request: CourseOutlineRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-course-outline', request, onProgress);
  }

  /**
   * Generate module content using AI (background)
   */
  async generateModuleContent(
    request: ModuleContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-module-content', request, onProgress);
  }

  /**
   * Generate multiple modules at once using AI (background, step-by-step)
   */
  async generateMultipleModules(
    request: MultipleModulesRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-multiple-modules', request, onProgress);
  }

  /**
   * Generate multiple lessons at once using AI (background, step-by-step)
   */
  async generateMultipleLessons(
    request: MultipleLessonsRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-multiple-lessons', request, onProgress);
  }

  /**
   * Generate lesson content (background)
   */
  async generateLessonContent(
    request: LessonContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-lesson-content', request, onProgress);
  }
  /**
   * Generate module content with enhanced features (background)
   */
  async generateModuleContentEnhanced(
    request: ModuleContentRequest,
    options?: {
      trackProgress?: boolean;
      qualityThreshold?: number;
    },
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-module-content', {
      ...request,
      ...options,
    }, onProgress);
  }

  /**
   * Generate quiz questions using AI (background)
   */
  async generateQuizQuestions(
    request: QuizQuestionsRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-quiz-questions', request, onProgress);
  }

  /**
   * Generate assignment using AI (background)
   */
  async generateAssignment(
    request: AssignmentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-assignment', request, onProgress);
  }

  /**
   * Generate final project using AI (background)
   */
  async generateFinalProject(
    request: FinalProjectRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-final-project', request, onProgress);
  }

  /**
   * Enhance existing content using AI (background — stepwise: analyze → enhance → cross-reference)
   */
  async enhanceContent(
    request: EnhanceContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/enhance-content', request, onProgress);
  }

  /**
   * Generate quiz from actual lesson/module content (background task)
   */
  async generateQuizFromContent(
    request: QuizFromContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-quiz-from-content', request, onProgress);
  }

  /**
   * Generate assignment from actual lesson/module content (background task)
   */
  async generateAssignmentFromContent(
    request: AssignmentFromContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-assignment-from-content', request, onProgress);
  }

  /**
   * Generate project from actual module content (background task)
   */
  async generateProjectFromContent(
    request: ProjectFromContentRequest,
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-project-from-content', request, onProgress);
  }

  /**
   * Generate mixed content lesson with template support (background task)
   */
  async generateMixedContent(
    request: {
      course_id: number;
      module_id: number;
      lesson_title: string;
      lesson_description?: string;
      template_id?: string;
      existing_sections?: any[];
    },
    onProgress?: TaskProgressCallback,
    onTaskStart?: (taskId: string) => void,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/generate-mixed-content', request, onProgress, onTaskStart);
  }

  /**
   * Enhance a specific section of mixed content (background — stepwise)
   */
  async enhanceSectionContent(
    request: {
      section_type: string;
      section_content: string;
      context?: {
        lesson_title?: string;
        section_position?: string;
        previous_section?: string;
        course_title?: string;
        module_title?: string;
      };
      course_id?: number;
    },
    onProgress?: TaskProgressCallback,
  ): Promise<AIResponse> {
    return this.runInBackground('/ai-agent/enhance-section-content', request, onProgress);
  }
}

export const aiAgentService = new AIAgentService();
export default aiAgentService;