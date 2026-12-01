import { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import { StudentApiService } from '@/services/studentApi';
import { InteractionEvent } from '../types';
import {
  ASSIGNMENT_PASSING_THRESHOLD,
  DEFAULT_QUIZ_PASSING_THRESHOLD,
  LESSON_ENGAGEMENT_THRESHOLD,
  LESSON_PASSING_THRESHOLD,
  LESSON_READING_PROGRESS_THRESHOLD,
  calculateLessonScore,
  videoWatchGate,
} from '../utils/learningRules';

interface UseProgressTrackingProps {
  currentLesson: any;
  currentModuleId: number | null;
  showCelebration: boolean;
  contentRef?: any;
  interactionHistory: InteractionEvent[];
  hasQuiz?: boolean;
  hasAssignment?: boolean;
  quizScore?: number; // Current lesson quiz score (0-100)
  assignmentScore?: number; // Current lesson assignment score (0-100)
  videoProgress?: number; // Video watch progress (0-100%)
  videoCurrentTime?: number; // Current playback position in seconds
  videoDuration?: number; // Total video duration in seconds
  videoCompleted?: boolean; // Whether video reached 90% threshold
  // Per-index coverage for mixed-content lessons ({sectionIndex: coveragePct})
  mixedVideoProgress?: Record<number, number>;
  // Section-based tracking (from InteractiveStepThroughViewer)
  viewedSections?: number; // Number of sections viewed so far
  totalSections?: number; // Total number of sections in the lesson
}

export const useProgressTracking = ({
  currentLesson,
  currentModuleId,
  showCelebration,
  contentRef,
  interactionHistory,
  hasQuiz = false,
  hasAssignment = false,
  quizScore = 0,
  assignmentScore = 0,
  videoProgress = 0,
  videoCurrentTime = 0,
  videoDuration = 0,
  videoCompleted = false,
  mixedVideoProgress,
  viewedSections = 0,
  totalSections = 0
}: UseProgressTrackingProps) => {
  const [readingProgress, setReadingProgress] = useState<number>(0);
  const [timeSpent, setTimeSpent] = useState<number>(0);
  const [scrollProgress, setScrollProgress] = useState<number>(0);
  const [engagementScore, setEngagementScore] = useState<number>(0);
  const [lessonScore, setLessonScore] = useState<number>(0);
  const [savedVideoProgress, setSavedVideoProgress] = useState(0);
  const [savedVideoCurrentTime, setSavedVideoCurrentTime] = useState(0);
  const [savedVideoDuration, setSavedVideoDuration] = useState(0);
  const [savedVideoCompleted, setSavedVideoCompleted] = useState(false);
  // Per-index mixed-content coverage loaded from the backend (JSON string or object)
  const [savedMixedVideoProgress, setSavedMixedVideoProgress] = useState<Record<number, number>>({});
  const [isLessonCompleted, setIsLessonCompleted] = useState<boolean>(false);
  const [completionInProgress, setCompletionInProgress] = useState<boolean>(false);
  const [nextLessonInfo, setNextLessonInfo] = useState<any>(null);

  const startTimeRef = useRef<number>(Date.now());
  const maxScrollProgressRef = useRef<number>(0); // Track maximum scroll progress reached
  const maxReadingProgressRef = useRef<number>(0); // Track maximum reading progress reached
  const maxEngagementScoreRef = useRef<number>(0); // Track maximum engagement score reached
  const [progressLoaded, setProgressLoaded] = useState<boolean>(false);
  // The lesson id the saved* snapshot belongs to. Consumers must wait for
  // this to match the active lesson; otherwise a lesson switch briefly exposes
  // the previous lesson's saved video coverage before the new load resolves.
  const [loadedProgressLessonId, setLoadedProgressLessonId] = useState<number | null>(null);
  const progressRequestRef = useRef(0);
  const activeLessonIdRef = useRef<number | null>(null);
  const saveInFlightRef = useRef<Promise<any> | null>(null);

  // Single source of truth for the video watch requirement: engagement
  // weighting, section-view gating, and completion all read this one gate so
  // they can never disagree about whether the videos were actually watched.
  const videoGate = useMemo(
    () =>
      videoWatchGate({
        contentType: currentLesson?.content_type,
        contentData: currentLesson?.content_data ?? currentLesson?.content,
        videoProgress,
        videoCompleted,
        mixedVideoProgress,
      }),
    [
      currentLesson?.content_type,
      currentLesson?.content_data,
      currentLesson?.content,
      videoProgress,
      videoCompleted,
      mixedVideoProgress,
    ]
  );
  
  // Completion threshold (80%)
  const COMPLETION_THRESHOLD = LESSON_PASSING_THRESHOLD;

  activeLessonIdRef.current = currentLesson?.id ?? null;

  // Load existing progress from backend
  const loadExistingProgress = useCallback(async () => {
    if (!currentLesson) return;
    const requestId = ++progressRequestRef.current;
    const lessonId = currentLesson.id;
    
    try {
      const response = await StudentApiService.getLessonProgress(lessonId);
      if (requestId !== progressRequestRef.current) return;
      const existingProgress = response.progress;
      
      if (existingProgress) {
        console.log('📊 Loaded existing progress:', existingProgress);
        
        // Set progress from backend
        setReadingProgress(existingProgress.reading_progress || 0);
        setLessonScore(existingProgress.lesson_score || 0);
        setScrollProgress(existingProgress.scroll_progress || 0);
        setEngagementScore(existingProgress.engagement_score || 0);
        setIsLessonCompleted(existingProgress.completed || false);
        setSavedVideoProgress(existingProgress.video_progress || 0);
        setSavedVideoCurrentTime(existingProgress.video_current_time || 0);
        setSavedVideoDuration(existingProgress.video_duration || 0);
        setSavedVideoCompleted(existingProgress.video_completed || false);
        // Parse per-index mixed coverage (stored server-side as a JSON string)
        try {
          const rawMixed = existingProgress.mixed_video_progress;
          const parsedMixed = typeof rawMixed === 'string' ? JSON.parse(rawMixed || '{}') : (rawMixed || {});
          const coverageByIndex: Record<number, number> = {};
          if (parsedMixed && typeof parsedMixed === 'object') {
            Object.entries(parsedMixed).forEach(([key, value]) => {
              const idx = Number(key);
              if (!Number.isFinite(idx)) return;
              const cov = typeof value === 'number' ? value : Number((value as any)?.progress);
              if (Number.isFinite(cov)) coverageByIndex[idx] = Math.max(0, Math.min(100, cov));
            });
          }
          setSavedMixedVideoProgress(coverageByIndex);
        } catch {
          setSavedMixedVideoProgress({});
        }
        
        // Initialize max progress refs with loaded values
        maxScrollProgressRef.current = existingProgress.scroll_progress || 0;
        maxReadingProgressRef.current = existingProgress.reading_progress || 0;
        maxEngagementScoreRef.current = existingProgress.engagement_score || 0;
        
        // If lesson is completed, prevent further tracking
        if (existingProgress.completed) {
          console.log('✅ Lesson already completed, disabling progress tracking');
          setCompletionInProgress(false);
        }
        
        // If lesson has progress, adjust the start time to account for existing time
        if (existingProgress.time_spent > 0) {
          startTimeRef.current = Date.now() - (existingProgress.time_spent * 1000);
          setTimeSpent(existingProgress.time_spent);
        }
        
        setProgressLoaded(true);
        setLoadedProgressLessonId(lessonId);
      } else {
        // No existing progress, start fresh
        setProgressLoaded(true);
        setLoadedProgressLessonId(lessonId);
      }
    } catch (error) {
      console.error('Failed to load existing progress:', error);
      if (requestId === progressRequestRef.current) {
        setProgressLoaded(true); // Continue even if load fails
        setLoadedProgressLessonId(lessonId);
      }
    }
  }, [currentLesson]);

  // Update reading progress based on scroll and time
  const updateReadingProgress = useCallback(() => {
    if (showCelebration || !progressLoaded || isLessonCompleted) return;
    
    const currentTime = Date.now();
    const timeSinceStart = (currentTime - startTimeRef.current) / 1000;
    
    let currentScrollProgress = 0;
    
    if (contentRef.current) {
      const element = contentRef.current;
      const scrollTop = element.scrollTop;
      const scrollHeight = element.scrollHeight - element.clientHeight;
      
      if (scrollHeight > 0) {
        currentScrollProgress = (scrollTop / scrollHeight) * 100;
      } else {
        currentScrollProgress = Math.min(100, (timeSinceStart / 180) * 100);
      }
    }
    
    // Only update scroll progress if it's higher than the maximum reached
    // This prevents progress from going down when scrolling up
    const newMaxScrollProgress = Math.max(maxScrollProgressRef.current, currentScrollProgress);
    maxScrollProgressRef.current = newMaxScrollProgress;
    
    setScrollProgress(Math.min(100, Math.max(0, newMaxScrollProgress)));
    
    const timeProgress = Math.min(100, (timeSinceStart / 300) * 100);
    
    // Calculate section-based progress if sections are available
    let combinedProgress: number;
    if (totalSections > 0) {
      // Section progress: percentage of sections actually viewed
      const sectionsProgress = (viewedSections / totalSections) * 100;
      // Time-based reading buffer (~20s per section), capped at 60 so that
      // elapsed time alone can never push reading progress to completion.
      const sectionTimeBuffer = Math.min(60, (timeSinceStart / (totalSections * 20)) * 100);
      // Use max of section progress and time buffer
      combinedProgress = Math.max(sectionsProgress, sectionTimeBuffer);
    } else {
      combinedProgress = Math.max(newMaxScrollProgress, timeProgress);
    }
    
    // Only update reading progress if it's higher than the maximum reached
    // This ensures reading progress never decreases
    const newMaxReadingProgress = Math.max(maxReadingProgressRef.current, combinedProgress);
    maxReadingProgressRef.current = newMaxReadingProgress;
    
    setReadingProgress(newMaxReadingProgress);
    
    if (currentScrollProgress > 0 || timeSinceStart > 10) {
    }
    
    const sectionProgress = totalSections > 0 ? viewedSections / totalSections : 0;
    const engagementFactors = {
      scrollProgress: newMaxScrollProgress / 100,
      timeSpent: Math.min(timeSinceStart / 600, 1),
      interactions: Math.min(interactionHistory.length / 10, 1),
      // Use elapsed lesson time, not the number of scroll/timer events. The
      // old event counter added two seconds on every call and inflated
      // engagement whenever a user scrolled or the timer re-rendered.
      consistency: Math.min(timeSinceStart / 300, 1),
      // Honest watch ratio: the average across every video the lesson
      // declares (unwatched videos weigh zero), not the max — watching one
      // video of two must not read as "fully watched" engagement.
      videoWatchProgress: videoGate.videoWatchRatio,
      sectionCompletion: sectionProgress,        // Add section navigation progress
    };
    
    // Dynamic engagement scoring based on content type
    let newEngagementScore: number;
    
    if (videoGate.hasVideoContent) {
      // For video content: video progress is major factor (40%), scroll (10%), time (15%), interactions (10%), consistency (5%), section (20%)
      // Video-bearing lessons stay on this formula even before playback
      // starts, so an unwatched video caps engagement at 60 instead of
      // letting time/scroll alone carry it to 100.
      newEngagementScore = (
        engagementFactors.videoWatchProgress * 0.4 +
        engagementFactors.scrollProgress * 0.1 +
        engagementFactors.timeSpent * 0.15 +
        engagementFactors.interactions * 0.1 +
        engagementFactors.consistency * 0.05 +
        engagementFactors.sectionCompletion * 0.2
      ) * 100;
    } else if (totalSections > 0) {
      // For section-based content: section completion (40%), time (25%), interactions (15%), consistency (10%), scroll (10%)
      newEngagementScore = (
        engagementFactors.sectionCompletion * 0.4 +
        engagementFactors.timeSpent * 0.25 +
        engagementFactors.interactions * 0.15 +
        engagementFactors.consistency * 0.1 +
        engagementFactors.scrollProgress * 0.1
      ) * 100;
    } else {
      // For text/mixed content without video: original formula
      newEngagementScore = (
        engagementFactors.scrollProgress * 0.3 +
        engagementFactors.timeSpent * 0.3 +
        engagementFactors.interactions * 0.2 +
        engagementFactors.consistency * 0.2
      ) * 100;
    }
    
    // Ensure engagement score never decreases
    const finalEngagementScore = Math.max(maxEngagementScoreRef.current, newEngagementScore);
    maxEngagementScoreRef.current = finalEngagementScore;
    setEngagementScore(finalEngagementScore);
    
    const estimatedScore = calculateLessonScore({
      readingProgress: maxReadingProgressRef.current,
      engagementScore: finalEngagementScore,
      quizScore,
      assignmentScore,
      hasQuiz,
      hasAssignment,
    });
    setLessonScore(prev => Math.max(prev, estimatedScore));
  }, [interactionHistory.length, showCelebration, contentRef, progressLoaded, isLessonCompleted, hasQuiz, hasAssignment, quizScore, assignmentScore, videoGate, videoCurrentTime, videoDuration, viewedSections, totalSections]);

  // Check if lesson should auto-complete based on 80% lesson score
  const checkAutoCompletion = useCallback(() => {
    // Don't auto-complete if:
    // - Already completed
    // - Completion already in progress
    // - Not loaded progress yet
    if (isLessonCompleted || completionInProgress || !progressLoaded) {
      return false;
    }

    // Video gate: a lesson whose videos were not watched to 90% never
    // auto-completes, no matter how high reading/engagement/assessment
    // scores climb. The backend re-checks the same requirement.
    if (videoGate.hasUnwatchedVideo) {
      console.log('⏸️ Auto-completion waiting: watch the lesson videos to 90% first');
      return false;
    }

    // Calculate the actual lesson score based on available components
    // NOW INCLUDES quiz and assignment scores so auto-completion works for all lesson types
    let actualScore = 0;
    if (!hasQuiz && !hasAssignment) {
      // No assessments: Reading 50%, Engagement 50%
      actualScore = (readingProgress * 0.5) + (engagementScore * 0.5);
    } else if (hasQuiz && !hasAssignment) {
      // Quiz only: Reading 35%, Engagement 35%, Quiz 30%
      actualScore = (readingProgress * 0.35) + (engagementScore * 0.35) + (quizScore * 0.30);
    } else if (!hasQuiz && hasAssignment) {
      // Assignment only: Reading 35%, Engagement 35%, Assignment 30%
      actualScore = (readingProgress * 0.35) + (engagementScore * 0.35) + (assignmentScore * 0.30);
    } else {
      // Both: Reading 25%, Engagement 25%, Quiz 25%, Assignment 25%
      actualScore = (readingProgress * 0.25) + (engagementScore * 0.25) + (quizScore * 0.25) + (assignmentScore * 0.25);
    }

    // Mirror the backend's minimum component requirements before making a
    // completion request. The backend still performs the final authoritative
    // check, but this avoids repeatedly calling it with impossible payloads.
    const readingRequirementsMet =
      (readingProgress >= LESSON_READING_PROGRESS_THRESHOLD &&
        engagementScore >= LESSON_ENGAGEMENT_THRESHOLD) ||
      actualScore >= COMPLETION_THRESHOLD;
    const quizRequirementsMet = !hasQuiz || quizScore >= DEFAULT_QUIZ_PASSING_THRESHOLD;
    const assignmentRequirementsMet = !hasAssignment || assignmentScore >= ASSIGNMENT_PASSING_THRESHOLD;
    const meetsScoreThreshold =
      actualScore >= COMPLETION_THRESHOLD &&
      readingRequirementsMet &&
      quizRequirementsMet &&
      assignmentRequirementsMet;

    if (meetsScoreThreshold) {
      console.log('✅ Auto-completion criteria met:', {
        actualScore: actualScore.toFixed(1),
        readingProgress: readingProgress.toFixed(1),
        engagementScore: engagementScore.toFixed(1),
        quizScore: quizScore.toFixed(1),
        assignmentScore: assignmentScore.toFixed(1),
        threshold: COMPLETION_THRESHOLD,
        hasQuiz,
        hasAssignment
      });
      return true;
    }

    console.log('📊 Auto-completion check - not yet met:', {
      actualScore: actualScore.toFixed(1),
      threshold: COMPLETION_THRESHOLD,
      remaining: (COMPLETION_THRESHOLD - actualScore).toFixed(1)
    });
    return false;
  }, [isLessonCompleted, completionInProgress, progressLoaded, videoGate, readingProgress, engagementScore, quizScore, assignmentScore, hasQuiz, hasAssignment]);

  // Auto-save progress and check for auto-completion
  // Always saves reading/engagement progress to prevent data loss
  // (especially for lessons with assignments pending review)
  const autoSaveProgress = useCallback(async (
    onAutoComplete?: (data: any) => void,
    forceSave: boolean = false
  ) => {
    if (!currentLesson || !progressLoaded) return;

    // Completed lessons still need their video evidence persisted: a rewatch
    // (or a repair of legacy coverage) must be recorded even though the lesson
    // completion flag is already set. Skip only when nothing new was watched.
    if (isLessonCompleted && !forceSave) {
      const hasNewVideoCoverage = videoProgress > savedVideoProgress + 0.5;
      const hasNewMixedCoverage = Object.entries(mixedVideoProgress || {}).some(
        ([key, value]) =>
          Number.isFinite(Number(value)) &&
          Number(value) > (savedMixedVideoProgress[Number(key)] || 0) + 0.5
      );
      if (!hasNewVideoCoverage && !hasNewMixedCoverage) return;
    }
    
    // Always save progress when there's meaningful progress to persist.
    // This is critical for lessons with assignments: the lesson score is capped
    // at 65% while assignment is pending review, but we must still save the
    // reading/engagement scores so they aren't lost on page reload.
    const hasMinimumProgress =
      readingProgress >= 5 ||
      engagementScore >= 5 ||
      scrollProgress >= 5 ||
      videoProgress >= 1 ||
      (mixedVideoProgress && Object.keys(mixedVideoProgress).length > 0);
    const shouldSave = forceSave || hasMinimumProgress;
    
    if (!shouldSave) {
      console.log(`📊 Progress not saved - minimal progress (reading ${readingProgress.toFixed(1)}%, engagement ${engagementScore.toFixed(1)}%)`);
      return;
    }
    
    if (saveInFlightRef.current) {
      // Serialize writes so a slower 10-second save cannot overwrite a newer
      // progress snapshot after the user changes lessons.
      await saveInFlightRef.current.catch(() => undefined);
    }

    const lessonId = currentLesson.id;
    const savePromise = (async () => {
      try {
      const saveReason = forceSave ? 'FORCED SAVE' : 
        `auto-save (reading ${readingProgress.toFixed(1)}%, engagement ${engagementScore.toFixed(1)}%, score ${lessonScore.toFixed(1)}%)`;
      console.log(`📤 Saving progress to database - ${saveReason}`);
      
      const response = await StudentApiService.updateLessonProgress(lessonId, {
        reading_progress: readingProgress,
        engagement_score: engagementScore,
        scroll_progress: scrollProgress,
        time_spent: Math.floor((Date.now() - startTimeRef.current) / 1000),
        video_progress: videoProgress,  // Include video progress percentage
        video_current_time: videoCurrentTime,  // Current playback position
        video_duration: videoDuration,  // Total video duration
        video_completed: videoCompleted,  // Whether 90% threshold reached
        // Per-index coverage for mixed-content lessons (empty object omitted)
        ...(mixedVideoProgress && Object.keys(mixedVideoProgress).length > 0
          ? { mixed_video_progress: mixedVideoProgress }
          : {}),
        auto_saved: !forceSave
      } as any);
      
      if (activeLessonIdRef.current !== lessonId) return response;

      console.log('Progress saved successfully', response);

      // Raise the persisted-video floor so the "anything new to save?" guard
      // above compares against what the backend now actually holds.
      setSavedVideoProgress(prev => Math.max(prev, videoProgress));
      if (videoCurrentTime > 0) {
        setSavedVideoCurrentTime(prev => Math.max(prev, videoCurrentTime));
      }
      if (videoDuration > 0) {
        setSavedVideoDuration(prev => Math.max(prev, videoDuration));
      }
      if (videoCompleted) setSavedVideoCompleted(true);
      setSavedMixedVideoProgress(prev => {
        const merged = { ...prev };
        Object.entries(mixedVideoProgress || {}).forEach(([key, value]) => {
          const idx = Number(key);
          if (Number.isFinite(idx) && Number.isFinite(Number(value))) {
            merged[idx] = Math.max(merged[idx] || 0, Number(value));
          }
        });
        return merged;
      });

      // Check if backend auto-completed the lesson
      if (response.auto_completed) {
        console.log('🎉 Lesson auto-completed by backend!', response.completion_message);
        setIsLessonCompleted(true);
        // For lesson score from backend, only update if higher (prevent regression)
        const backendScore = response.progress?.lesson_score || 0;
        setLessonScore(prev => Math.max(prev, backendScore));
        
        // Store next lesson info if available
        if (response.next_lesson_unlocked && response.next_lesson) {
          setNextLessonInfo(response.next_lesson);
          console.log('🔓 Next lesson unlocked:', response.next_lesson);
        }
        
        // Trigger completion callback
        if (onAutoComplete) {
          onAutoComplete({
            type: 'auto_completed',
            lessonId,
            moduleId: currentModuleId,
            lessonScore: response.progress?.lesson_score,
            nextLesson: response.next_lesson,
            message: response.completion_message
          });
        }
      } else if (response.progress?.lesson_score) {
        // Update lesson score from backend, but never decrease
        const backendScore = response.progress.lesson_score;
        setLessonScore(prev => Math.max(prev, backendScore));
      }
      
      return response;
      } catch (error) {
        console.error('Save failed:', error);
        throw error;
      }
    })();

    saveInFlightRef.current = savePromise;
    try {
      return await savePromise;
    } finally {
      if (saveInFlightRef.current === savePromise) saveInFlightRef.current = null;
    }
  }, [currentLesson, currentModuleId, readingProgress, engagementScore, scrollProgress, videoProgress, videoCurrentTime, videoDuration, videoCompleted, mixedVideoProgress, isLessonCompleted, lessonScore, progressLoaded, savedVideoProgress, savedMixedVideoProgress]);

  // Force save progress regardless of score threshold
  // Used when user manually triggers actions like unlocking next module
  const forceSaveProgress = useCallback(async () => {
    console.log('💾 Force saving lesson progress...');
    return autoSaveProgress(undefined, true);
  }, [autoSaveProgress]);

  // Handle automatic lesson completion with enhanced requirements checking
  const handleAutoLessonCompletion = useCallback(async (
    onComplete: (data: any) => void,
    onError?: (error: any) => void
  ) => {
    if (!currentLesson || completionInProgress || isLessonCompleted) {
      console.log('⏭️ Skipping completion:', { currentLesson: !!currentLesson, completionInProgress });
      return;
    }
    
    // CRITICAL: Check if auth token is available before attempting API call
    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
    if (!token) {
      console.warn('⚠️ Auth token not available - delaying completion attempt');
      if (onError) {
        onError({ type: 'auth_not_ready', message: 'Authentication not ready yet' });
      }
      return;
    }
    
    const timeSpentSeconds = Math.floor((Date.now() - startTimeRef.current) / 1000);
    
    try {
      setCompletionInProgress(true);
      
      console.log('🎯 Attempting to complete lesson with enhanced requirements check:', {
        lessonId: currentLesson.id,
        progressData: {
          time_spent: timeSpentSeconds,
          reading_progress: readingProgress,
          engagement_score: engagementScore,
          scroll_progress: scrollProgress,
          video_progress: videoProgress,
          completion_method: 'automatic'
        }
      });
      
      const result = await StudentApiService.completeLesson(currentLesson.id, {
        time_spent: timeSpentSeconds,
        reading_progress: readingProgress,
        engagement_score: engagementScore,
        scroll_progress: scrollProgress,
        video_progress: videoProgress,
        ...(mixedVideoProgress && Object.keys(mixedVideoProgress).length > 0
          ? { mixed_video_progress: mixedVideoProgress }
          : {}),
        completion_method: 'automatic'
      });

      if (activeLessonIdRef.current !== currentLesson.id) return;
      
      // Check result status
      if (result.completed && activeLessonIdRef.current === currentLesson.id) {
        // Successfully completed with all requirements met
        setIsLessonCompleted(true);
        
        console.log('✅ Lesson completed successfully:', result);
        
        onComplete({
          type: 'lesson_completed',
          lessonId: currentLesson.id,
          moduleId: currentModuleId,
          timestamp: new Date().toISOString(),
          timeSpent: timeSpentSeconds,
          engagementScore: engagementScore,
          finalScore: result.final_score,
          requirements: result.requirements,
          backendResult: result,
          achievements: result.new_achievements || null
        });
      } else if (result.progress_saved) {
        // Progress saved but not complete - requirements not met
        console.log('📊 Progress saved, but lesson not complete:', result);
        
        // Don't mark as completed, but update scores
        if (result.current_scores?.lesson_score) {
          setLessonScore(result.current_scores.lesson_score);
        }
        
        if (onError) {
          onError({
            type: 'requirements_not_met',
            message: result.message,
            requirements: result.requirements,
            missingRequirements: result.requirements?.missing_requirements || [],
            currentScores: result.current_scores
          });
        }
      } else {
        // Other failure case
        console.log('❌ Lesson completion failed:', result);
        if (onError) {
          onError({
            type: 'completion_failed',
            message: result.message || 'Failed to complete lesson',
            requirements: result.requirements
          });
        }
      }
      
    } catch (error: any) {
      console.error('❌ Failed to complete lesson:', error);
      if (activeLessonIdRef.current !== currentLesson.id) return;
      
      // Handle different error scenarios
      if (error?.response?.status === 202 && error?.response?.data?.progress_saved) {
        // Progress saved but requirements not met (202 Accepted)
        console.log('📊 Progress saved but requirements not met:', error?.response?.data);
        
        if (onError) {
          onError({
            type: 'requirements_not_met',
            message: error.response.data.message,
            requirements: error.response.data.requirements,
            missingRequirements: error.response.data.requirements?.missing_requirements || [],
            currentScores: error.response.data.current_scores
          });
        }
      } else if (error?.response?.status === 402 && error?.response?.data?.quiz_required) {
        console.log('📝 Quiz is required for this lesson:', error?.response?.data?.quiz_info);
        
        if (onError) {
          onError({
            type: 'quiz_required',
            ...error?.response?.data?.quiz_info
          });
        }
      } else if (error?.response?.status === 200 || (error?.response?.status === 400 && error?.response?.data?.message?.includes('already completed'))) {
        console.log('✅ Lesson was already completed in database');
        setIsLessonCompleted(true);
        
        onComplete({
          type: 'lesson_already_completed',
          lessonId: currentLesson.id,
          moduleId: currentModuleId,
          timestamp: new Date().toISOString(),
          timeSpent: timeSpentSeconds,
          engagementScore: engagementScore,
          backendResult: error?.response?.data
        });
      } else {
        console.error('⚠️ Unexpected error completing lesson:', error);
        if (onError) {
          onError({
            type: 'error',
            message: error?.response?.data?.message || 'Failed to complete lesson',
            error: error
          });
        }
      }
    } finally {
      setCompletionInProgress(false);
    }
  }, [currentLesson, currentModuleId, readingProgress, engagementScore, scrollProgress, videoProgress, videoCurrentTime, videoDuration, videoCompleted, mixedVideoProgress, completionInProgress, isLessonCompleted]);

  // Reset progress and load existing data when lesson changes
  useEffect(() => {
    if (currentLesson) {
      activeLessonIdRef.current = currentLesson.id;
      progressRequestRef.current += 1;
      completionInProgress && setCompletionInProgress(false);
      // Reset to defaults first
      startTimeRef.current = Date.now();
      setReadingProgress(0);
      setScrollProgress(0);
      setEngagementScore(0);
      setTimeSpent(0);
      setSavedVideoProgress(0);
      setSavedVideoCurrentTime(0);
      setSavedVideoDuration(0);
      setSavedVideoCompleted(false);
      setSavedMixedVideoProgress({});
      setIsLessonCompleted(false);
      maxScrollProgressRef.current = 0; // Reset max scroll progress
      maxReadingProgressRef.current = 0; // Reset max reading progress
      maxEngagementScoreRef.current = 0; // Reset max engagement score
      setProgressLoaded(false);
      setLoadedProgressLessonId(null);
      
      // Then load existing progress from backend
      loadExistingProgress();
    }
  }, [currentLesson?.id, loadExistingProgress]);

  // Time tracking - more frequent updates for better responsiveness
  useEffect(() => {
    const timer = setInterval(() => {
      if (showCelebration) return;
      
      setTimeSpent(Math.floor((Date.now() - startTimeRef.current) / 1000));
      updateReadingProgress();
    }, 1000); // Update every 1 second instead of 2 for more frequent saves
    
    return () => clearInterval(timer);
  }, [updateReadingProgress, showCelebration]);

  // Auto-save timer with auto-completion check - more frequent for better data persistence.
  // Runs for completed lessons too: re-watching a video (or repairing legacy
  // coverage) must still persist, and the save guard inside autoSaveProgress
  // skips the write unless there is genuinely new video evidence.
  useEffect(() => {
    if (currentLesson && progressLoaded) {
      // Save progress every 10 seconds instead of 30 for better data persistence
      const timer = setInterval(() => autoSaveProgress(), 10000);
      return () => clearInterval(timer);
    }
  }, [currentLesson, autoSaveProgress, progressLoaded]);

  // Save progress on page unload (refresh/close) and visibility change (tab switch)
  // Uses sendBeacon for reliable delivery during page unload
  useEffect(() => {
    if (!currentLesson || !progressLoaded) return;

    const saveViaBeacon = () => {
      // Only save if there's meaningful progress. Video-only sessions may
      // never scroll, so video telemetry counts as meaningful too.
      const reading = maxReadingProgressRef.current;
      const engagement = maxEngagementScoreRef.current;
      const scroll = maxScrollProgressRef.current;
      const hasVideoEvidence =
        (videoProgress || 0) > 0 ||
        (videoCurrentTime || 0) > 0 ||
        (mixedVideoProgress && Object.keys(mixedVideoProgress).length > 0);
      if (reading < 1 && engagement < 1 && scroll < 1 && !hasVideoEvidence) return;

      try {
        const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
        if (!token) return;

        const apiBaseUrl = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:5001/api/v1';
        const url = `${apiBaseUrl}/student/lessons/${currentLesson.id}/progress`;
        const payload = JSON.stringify({
          reading_progress: reading,
          engagement_score: engagement,
          scroll_progress: scroll,
          time_spent: Math.floor((Date.now() - startTimeRef.current) / 1000),
          video_progress: videoProgress,
          video_current_time: videoCurrentTime,
          video_duration: videoDuration,
          video_completed: videoCompleted,
          ...(mixedVideoProgress && Object.keys(mixedVideoProgress).length > 0
            ? { mixed_video_progress: mixedVideoProgress }
            : {}),
          auto_saved: true
        });

        // sendBeacon is the most reliable way to send data during page unload
        // sendBeacon doesn't support custom headers, so use fetch with keepalive instead
        fetch(url, {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${token}`,
            'Content-Type': 'application/json'
          },
          body: payload,
          keepalive: true  // Ensures request completes even after page unloads
        }).catch(() => {
          // No authenticated sendBeacon fallback is possible because Beacon
          // requests cannot carry the bearer header used by this API.
        });
        
        console.log('💾 Saved progress via keepalive fetch on page unload/hide');
      } catch (error) {
        console.error('Failed to save progress on unload:', error);
      }
    };

    const handleBeforeUnload = () => {
      saveViaBeacon();
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        saveViaBeacon();
      }
    };

    window.addEventListener('beforeunload', handleBeforeUnload);
    document.addEventListener('visibilitychange', handleVisibilityChange);

    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [currentLesson?.id, progressLoaded, videoProgress, videoCurrentTime, videoDuration, videoCompleted, mixedVideoProgress]);

  return {
    readingProgress,
    timeSpent,
    scrollProgress,
    engagementScore,
    lessonScore,
    isLessonCompleted,
    completionInProgress,
    progressLoaded,
    loadedProgressLessonId,
    // True while any video in the lesson is below the 90% watch threshold.
    hasUnwatchedVideo: videoGate.hasUnwatchedVideo,
    savedVideoProgress,
    savedVideoCurrentTime,
    savedVideoDuration,
    savedVideoCompleted,
    savedMixedVideoProgress,
    nextLessonInfo,
    completionThreshold: COMPLETION_THRESHOLD,
    updateReadingProgress,
    autoSaveProgress,
    forceSaveProgress,
    handleAutoLessonCompletion,
    setIsLessonCompleted,
    setCompletionInProgress,
    loadExistingProgress,
    checkAutoCompletion,
    setNextLessonInfo
  };
};
