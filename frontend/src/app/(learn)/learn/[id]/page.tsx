"use client";

import { useAuth } from '@/contexts/AuthContext';
import { useParams } from 'next/navigation';
import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { StudentApiService } from '@/services/studentApi';
import { AssessmentApiService, ProgressApiService } from '@/services/api';
import { EnhancedModuleUnlockService } from '@/services/enhancedModuleUnlockService';
import ContentAssignmentService, { type ContentQuiz, type ContentAssignment } from '@/services/contentAssignmentApi';
import { Card, CardContent } from '@/components/ui/card';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { Progress } from '@/components/ui/progress';
import { Loader2, AlertCircle, BookOpen, Award, X, Lock, Target, CheckCircle, ArrowRight, Unlock, Wifi, RefreshCw, CreditCard, Clock, CalendarDays } from 'lucide-react';
import Link from 'next/link';
import { useProgressiveLearning, useModuleAttempts, useModuleScoring } from '@/hooks/useProgressiveLearning';
import { motion, AnimatePresence } from 'framer-motion';
import PaymentModal from '@/components/payments/PaymentModal';
import CohortCountdownTimer from '@/components/enrollment/CohortCountdownTimer';

// Import custom components and utilities
import { LearningHeader } from './components/LearningHeader';
import { LearningSidebar } from './components/LearningSidebar';
import { LessonContent } from './components/LessonContent';
import { CelebrationModal } from './components/CelebrationModal';
import { UnlockAnimation } from './components/UnlockAnimation';
import { LessonScoreDisplay } from './components/LessonScoreDisplay';
import { ModuleUnlockErrorDialog } from '@/components/ui/ModuleUnlockErrorDialog';
import { useProgressTracking } from './hooks/useProgressTracking';
import { normalizeLessonContent, videoCoverageGroups } from '@/lib/lesson-content';
import { useNotesAutosave } from './hooks/useNotesAutosave';
import * as NavUtils from './utils/navigationUtils';
import {
  buildUnlockErrorInfo,
  failedLessonsFromEligibility,
  mergeMissingItems,
  summarizeRequirementLabels,
} from './utils/moduleUnlockGaps';
import {
  LESSON_PASSING_THRESHOLD,
  MODULE_PASSING_THRESHOLD,
  CERTIFICATE_PASSING_THRESHOLD,
  DEFAULT_QUIZ_PASSING_THRESHOLD,
  ASSIGNMENT_PASSING_THRESHOLD,
  VIDEO_WATCH_COMPLETE_THRESHOLD,
  calculateLessonScore,
} from './utils/learningRules';
import type { 
  CourseCompletion, 
  InteractionEvent, 
  ViewMode, 
  CourseData,
  ModuleStatus
} from './types';

// Helper functions for localStorage
const STORAGE_KEY_PREFIX = 'learn_progress_';

const saveLastLesson = (courseId: number, lessonId: number, moduleId: number) => {
  try {
    const key = `${STORAGE_KEY_PREFIX}${courseId}`;
    localStorage.setItem(key, JSON.stringify({
      lessonId,
      moduleId,
      timestamp: new Date().toISOString()
    }));
  } catch (error) {
    console.error('Failed to save lesson progress to localStorage:', error);
  }
};

const loadLastLesson = (courseId: number): { lessonId: number; moduleId: number } | null => {
  try {
    const key = `${STORAGE_KEY_PREFIX}${courseId}`;
    const stored = localStorage.getItem(key);
    if (stored) {
      const parsed = JSON.parse(stored);
      // Check if stored data is less than 7 days old
      const timestamp = new Date(parsed.timestamp);
      const now = new Date();
      const daysDiff = (now.getTime() - timestamp.getTime()) / (1000 * 60 * 60 * 24);
      if (daysDiff < 7) {
        return { lessonId: parsed.lessonId, moduleId: parsed.moduleId };
      }
    }
  } catch (error) {
    console.error('Failed to load lesson progress from localStorage:', error);
  }
  return null;
};

// Enhanced Learning Interface Component with Automatic Progress Tracking
const LearningPage = () => {
  const { user, isAuthenticated, isLoading: authLoading } = useAuth();
  const params = useParams();
  const courseId = parseInt(params.id as string);
  
  // Check if this is instructor view_as_student mode (client-side only)
  const [viewAsStudent, setViewAsStudent] = useState(false);
  const [mounted, setMounted] = useState(false);
  
  useEffect(() => {
    setMounted(true);
    if (typeof window !== 'undefined') {
      const urlParams = new URLSearchParams(window.location.search);
      setViewAsStudent(urlParams.get('view_as_student') === 'true');
    }
  }, []);
  
  // Core state - ALL HOOKS MUST BE DECLARED FIRST
  const [courseData, setCourseData] = useState<CourseData | null>(null);
  const [loading, setLoading] = useState(true);
  // Fatal load errors only (course/payment/cohort fetch failed with no usable
  // player state). Recoverable, in-context problems use `navError` below so a
  // single locked lesson never replaces the whole player.
  const [error, setError] = useState<string | null>(null);
  const [navError, setNavError] = useState<string | null>(null);
  // Cohort-level payment info from 402/403 response
  const [paymentInfo, setPaymentInfo] = useState<Record<string, any> | null>(null);
  const [isPaymentRequired, setIsPaymentRequired] = useState(false);
  const [isPaymentPending, setIsPaymentPending] = useState(false);
  const [isCohortNotStarted, setIsCohortNotStarted] = useState(false);
  const [cohortStartDate, setCohortStartDate] = useState<string | null>(null);
  const [cohortStartIso, setCohortStartIso] = useState<string | null>(null);
  const [countdown, setCountdown] = useState<{ days: number; hours: number; minutes: number; seconds: number } | null>(null);
  const [currentLesson, setCurrentLesson] = useState<any>(null);
  const [currentModuleId, setCurrentModuleId] = useState<number | null>(null);
  
  // Enhanced content state
  const [lessonQuiz, setLessonQuiz] = useState<ContentQuiz | null>(null);
  const [lessonAssignments, setLessonAssignments] = useState<ContentAssignment[]>([]);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentLoadedForLesson, setContentLoadedForLesson] = useState<number | null>(null);
  
  // Course Completion Tracking
  const [courseCompletion, setCourseCompletion] = useState<CourseCompletion>({
    totalLessons: 0,
    completedLessons: 0,
    totalQuizzes: 0,
    completedQuizzes: 0,
    totalAssignments: 0,
    completedAssignments: 0,
    overallScore: 0,
    passingThreshold: MODULE_PASSING_THRESHOLD
  });
  const [newBadgesEarned, setNewBadgesEarned] = useState<string[]>([]);
  const [showCertificateNotification, setShowCertificateNotification] = useState(false);
  // Content complete but certificate blocked (score / final assessment /
  // lesson gaps) — explained once instead of re-firing generation.
  const [certificateBlockedMessage, setCertificateBlockedMessage] = useState<string | null>(null);
  
  // UI Enhancement State
  const [showUnlockAnimation, setShowUnlockAnimation] = useState(false);
  const [unlockedModuleName, setUnlockedModuleName] = useState<string | null>(null);
  const [helpDialogOpen, setHelpDialogOpen] = useState(false);
  const [currentViewMode, setCurrentViewMode] = useState<ViewMode>('content');
  const [interactionHistory, setInteractionHistory] = useState<InteractionEvent[]>([]);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  
  // Auto-close sidebar on small screens when interface loads
  useEffect(() => {
    const checkScreenSize = () => {
      // Close sidebar on screens smaller than lg breakpoint (1024px)
      if (window.innerWidth < 1024) {
        setSidebarOpen(false);
      }
    };

    // Check on mount
    checkScreenSize();

    // Add listener for screen resize
    window.addEventListener('resize', checkScreenSize);

    // Cleanup
    return () => window.removeEventListener('resize', checkScreenSize);
  }, []); // Only run on mount

  // Update isPaymentRequired, isPaymentPending, and isCohortNotStarted
  // when error or paymentInfo changes
  useEffect(() => {
    if (error) {
      // Check if the backend reported cohort_not_started error type
      const cohortNotStarted =
        paymentInfo?.error_type === 'cohort_not_started' ||
        error.toLowerCase().includes('cohort has not started');
      setIsCohortNotStarted(cohortNotStarted);

      // Extract cohort start date from the message for display
      if (cohortNotStarted && paymentInfo?.message) {
        const dateMatch = paymentInfo.message.match(/begins on (.+?)\.?$/);
        if (dateMatch) {
          setCohortStartDate(dateMatch[1]);
        }
      }

      // Extract ISO date for countdown timer (from backend response)
      if (cohortNotStarted && paymentInfo?.cohort_start) {
        setCohortStartIso(paymentInfo.cohort_start);
      } else {
        setCohortStartIso(null);
      }

      // Check both the error message AND the explicit payment_required field
      // from the backend's cohort payment info for robustness.
      const paymentRequired =
        !cohortNotStarted && (
          error.toLowerCase().includes('payment required') ||
          error.toLowerCase().includes('payment must be') ||
          (paymentInfo?.payment_required === true)
        );
      setIsPaymentRequired(paymentRequired);

      // Check if the student has already submitted payment but it's pending admin verification
      // payment_status 'submitted' = bank_transfer/momo_pay_code initiated,
      // 'submitted_with_proof' = screenshot uploaded, 'pending_verification' = legacy screenshot
      // Note: 'pending' alone is NOT included because it's the default for new unpaid enrollments
      const paymentStatus = paymentInfo?.payment_status;
      const hasPendingPayment =
        paymentStatus === 'pending_verification' ||
        paymentStatus === 'submitted' ||
        paymentStatus === 'submitted_with_proof';
      setIsPaymentPending(hasPendingPayment);
    } else {
      setIsPaymentRequired(false);
      setIsPaymentPending(false);
      setIsCohortNotStarted(false);
      setCohortStartDate(null);
      setCohortStartIso(null);
      setCountdown(null);
    }
  }, [error, paymentInfo]);
  
  const [isBookmarked, setIsBookmarked] = useState(false);
  const [showCelebration, setShowCelebration] = useState(false);
  const [focusMode, setFocusMode] = useState(false);
  const [paymentModalOpen, setPaymentModalOpen] = useState(false);
  const [courseProjects, setCourseProjects] = useState<any[]>([]);
  const [lessonAssessments, setLessonAssessments] = useState<{ [lessonId: number]: any[] }>({});
  const [lessonCompletionStatus, setLessonCompletionStatus] = useState<{ [lessonId: number]: boolean }>({});
  const [quizLoadError, setQuizLoadError] = useState<string | null>(null);
  const [assignmentLoadError, setAssignmentLoadError] = useState<string | null>(null);
  const [quizCompletionStatus, setQuizCompletionStatus] = useState<{ [quizId: number]: { completed: boolean; score: number; passed: boolean } }>({});
  const [currentLessonQuizScore, setCurrentLessonQuizScore] = useState(0);
  const [currentLessonAssignmentScore, setCurrentLessonAssignmentScore] = useState(0);
  const [lessonScore, setLessonScore] = useState(0);
  // Trigger to force sidebar to re-fetch module progress (incremented on score change)
  const [sidebarProgressTrigger, setSidebarProgressTrigger] = useState(0);
  const activeLessonIdRef = useRef<number | null>(null);
  activeLessonIdRef.current = currentLesson?.id ?? null;

  const {
    lessonNotes,
    setLessonNotes,
    notesSaveStatus,
    flushNotes,
  } = useNotesAutosave(currentLesson?.id);
  
  // Track completion attempts to prevent multiple simultaneous calls
  const completionAttemptRef = useRef<number | null>(null);
  
  // Video tracking state
  const [videoProgress, setVideoProgress] = useState(0);
  const [videoCompleted, setVideoCompleted] = useState(false);
  const [videoCurrentTime, setVideoCurrentTime] = useState(0);
  const [videoDuration, setVideoDuration] = useState(0);
  
  // Mixed content video progress tracking (map of videoIndex -> progress)
  const [mixedContentVideoProgress, setMixedContentVideoProgress] = useState<Record<number, number>>({});
  const [mixedContentVideosCompleted, setMixedContentVideosCompleted] = useState<Set<number>>(new Set());

  // Coverage indices for every video section in a mixed/text lesson, grouped
  // by distinct media URL. Text lessons can embed videos too (markdown video
  // URLs are promoted to video blocks), so they use the same per-index
  // contract as mixed lessons. Duplicate embeds of one video share coverage.
  const mixedVideoGroups = useMemo(() => {
    const contentType = currentLesson?.content_type;
    if (contentType !== 'mixed' && contentType !== 'text') {
      return [] as Array<{ key: string; indices: number[] }>;
    }
    try {
      return videoCoverageGroups(
        normalizeLessonContent(
          currentLesson?.content_data || '',
          contentType
        ).sections
      );
    } catch {
      return [] as Array<{ key: string; indices: number[] }>;
    }
  }, [currentLesson?.content_type, currentLesson?.content_data]);

  // Section-based progress tracking
  const [viewedSections, setViewedSections] = useState(0);
  const [totalSections, setTotalSections] = useState(0);

  // Reset video progress when lesson changes
  useEffect(() => {
    console.log('🔄 Lesson changed, resetting video progress states');
    completionAttemptRef.current = null;
    setVideoProgress(0);
    setVideoCompleted(false);
    setVideoCurrentTime(0);
    setVideoDuration(0);
    setMixedContentVideoProgress({});
    setMixedContentVideosCompleted(new Set());
    setViewedSections(0);
    setTotalSections(0);
  }, [currentLesson?.id]);
  
  // Module progress requirements modal state
  const [showModuleProgressModal, setShowModuleProgressModal] = useState(false);
  const moduleProgressModalRef = useRef<HTMLDivElement | null>(null);
  const moduleProgressPreviousFocusRef = useRef<HTMLElement | null>(null);
  const [moduleProgressInfo, setModuleProgressInfo] = useState<{
    moduleName: string;
    nextModuleName: string;
    currentScore: number;
    requiredScore: number;
    missingItems: string[];
    breakdown: {
      courseContribution: number;
      quizzes: number;
      assignments: number;
      projects?: number;
      finalAssessment: number;
    };
    weights?: {
      courseContribution: number;
      quizzes: number;
      assignments: number;
      projects?: number;
      finalAssessment: number;
    };
    assessmentInfo?: {
      hasQuizzes: boolean;
      hasAssignments: boolean;
      hasProjects?: boolean;
      hasFinalAssessment: boolean;
      isReadingOnly: boolean;
    };
  } | null>(null);
  
  // Locked module requirements modal state
  const [showLockedModuleModal, setShowLockedModuleModal] = useState(false);
  const [lockedModuleInfo, setLockedModuleInfo] = useState<{
    moduleId: number;
    moduleTitle: string;
    moduleIndex: number;
    previousModuleTitle: string;
    previousModuleId: number;
    previousModuleScore: number;
    previousModuleLessonsCompleted: number;
    previousModuleTotalLessons: number;
    requiredScore: number;
  } | null>(null);
  const [lockedModuleEligibility, setLockedModuleEligibility] = useState<any | null>(null);
  const [lockedModuleEligibilityLoading, setLockedModuleEligibilityLoading] = useState(false);
  const [lockedModulePrevScoreBreakdown, setLockedModulePrevScoreBreakdown] = useState<{
    cumulative_score?: number;
    breakdown: {
      course_contribution: { score: number; weight: number };
      quizzes: { score: number; weight: number };
      assignments: { score: number; weight: number };
      projects?: { score: number; weight: number };
      final_assessment: { score: number; weight: number };
    };
    assessment_info?: {
      has_quizzes: boolean;
      has_assignments: boolean;
      has_projects?: boolean;
      has_final_assessment: boolean;
      is_reading_only: boolean;
    };
  } | null>(null);
  const [modalUnlocking, setModalUnlocking] = useState(false);
  
  // Module unlock error dialog state
  const [showUnlockErrorDialog, setShowUnlockErrorDialog] = useState(false);
  const [unlockErrorInfo, setUnlockErrorInfo] = useState<any>(null);
  const [unlockTargetModuleId, setUnlockTargetModuleId] = useState<number | null>(null);

  useEffect(() => {
    if (!showModuleProgressModal || !moduleProgressModalRef.current) return;
    moduleProgressPreviousFocusRef.current = document.activeElement as HTMLElement | null;
    const modal = moduleProgressModalRef.current;
    const focusable = Array.from(modal.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input, textarea, select, [tabindex]:not([tabindex="-1"])'
    ));
    focusable[0]?.focus();

    const handleModalKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setShowModuleProgressModal(false);
        return;
      }
      if (event.key !== 'Tab' || focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleModalKeyDown);
    return () => {
      document.removeEventListener('keydown', handleModalKeyDown);
      moduleProgressPreviousFocusRef.current?.focus();
      moduleProgressPreviousFocusRef.current = null;
    };
  }, [showModuleProgressModal]);
  
  // Refs for tracking
  const contentRef = useRef<HTMLDivElement | null>(null);
  const autoAdvanceTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const checkAndUnlockNextModuleRef = useRef<((showBlockers?: boolean) => Promise<void>) | null>(null);
  const certificateIssuedRef = useRef<boolean>(false);
  const unlockingRef = useRef<boolean>(false);
  const contentRequestRef = useRef(0);
  const navigationIntentRef = useRef(0);
  const bookmarkRequestRef = useRef(0);
  const assignmentPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastAssignmentStatusRef = useRef<string>('');
  const assignmentPollRequestRef = useRef(0);
  const courseRequestRef = useRef(0);
  const lessonCompletionRequestRef = useRef(0);

  // Authentication check effect - must be called after all hooks
  useEffect(() => {
    if (!mounted || authLoading) {
      return;
    }
    
    if (!isAuthenticated) {
      // Only redirect after component is mounted and auth loading is complete
      window.location.href = '/auth/login';
      return;
    }
  }, [mounted, isAuthenticated, authLoading]);
  
  // Progressive Learning Hooks
  const progressiveLearning = useProgressiveLearning(courseId, viewAsStudent);
  const moduleAttempts = useModuleAttempts(currentModuleId || 0);
  const moduleScoring = useModuleScoring(currentModuleId || 0);

  // Check if all lessons in current module are completed
  const checkModuleCompletion = useCallback(() => {
    if (!courseData?.course?.modules || !currentModuleId) return false;
    
    const currentModule = courseData.course.modules.find((m: any) => m.id === currentModuleId);
    if (!currentModule?.lessons) return false;
    
    const moduleLessons = currentModule.lessons || [];
    const completedCount = moduleLessons.filter((lesson: any) => 
      lessonCompletionStatus[lesson.id] === true
    ).length;
    
    const allLessonsCompleted = completedCount === moduleLessons.length && moduleLessons.length > 0;
    
    console.log(`📊 Module ${currentModuleId} completion check:`, {
      totalLessons: moduleLessons.length,
      completedLessons: completedCount,
      allCompleted: allLessonsCompleted
    });
    
    return allLessonsCompleted;
  }, [courseData?.course?.modules, currentModuleId, lessonCompletionStatus]);

  // Section progress handler
  const handleSectionProgress = useCallback((viewed: number, total: number) => {
    setViewedSections(viewed);
    setTotalSections(total);
  }, []);

  // Progress tracking hook (must be called before using readingProgress/engagementScore)
  const {
    readingProgress,
    timeSpent,
    scrollProgress,
    engagementScore,
    lessonScore: hookLessonScore,
    isLessonCompleted,
    setIsLessonCompleted,
    progressLoaded,
    loadedProgressLessonId,
    hasUnwatchedVideo,
    savedVideoProgress,
    savedVideoCurrentTime,
    savedVideoDuration,
    savedVideoCompleted,
    savedMixedVideoProgress,
    nextLessonInfo,
    completionThreshold,
    updateReadingProgress,
    handleAutoLessonCompletion,
    checkAutoCompletion,
    autoSaveProgress,
    forceSaveProgress,
    setNextLessonInfo
  } = useProgressTracking({
    currentLesson,
    currentModuleId,
    showCelebration,
    contentRef,
    interactionHistory,
    hasQuiz: !!lessonQuiz,
    hasAssignment: lessonAssignments.length > 0,
    quizScore: currentLessonQuizScore,  // Pass quiz score for auto-completion
    assignmentScore: currentLessonAssignmentScore,  // Pass assignment score for auto-completion
    videoProgress,  // Pass video progress to tracking hook
    videoCurrentTime,  // Pass current playback time
    videoDuration,  // Pass total video duration
    videoCompleted,  // Pass completion status
    mixedVideoProgress: mixedContentVideoProgress,  // Per-index coverage for mixed lessons
    viewedSections,  // Section-based tracking
    totalSections
  });

  // Handle auto-completion event (lesson reached 80% score)
  const handleAutoCompletionEvent = useCallback((data: any) => {
    console.log('🎉 Auto-completion event received:', data);
    setShowCelebration(true);
    
    // Update lesson completion status
    if (currentLesson?.id) {
      setLessonCompletionStatus(prev => ({
        ...prev,
        [currentLesson.id]: true
      }));
    }
    
    // Show toast notification
    if (data.message) {
      console.log(data.message);
    }
    
    // If next lesson is available, offer to navigate
    if (data.nextLesson) {
      console.log('🔓 Next lesson available:', data.nextLesson);
    }
  }, [currentLesson?.id]);

  useEffect(() => {
    if (!progressLoaded || !currentLesson || loadedProgressLessonId !== currentLesson.id) return;
    // Merge (never regress): live watching that outpaces the loaded snapshot
    // must not be overwritten by an older persisted value.
    setVideoProgress(prev => Math.max(prev, savedVideoProgress));
    setVideoCurrentTime(prev => (savedVideoCurrentTime > 0 ? Math.max(prev, savedVideoCurrentTime) : prev));
    if (savedVideoDuration > 0) setVideoDuration(prev => Math.max(prev, savedVideoDuration));
    if (savedVideoCompleted) setVideoCompleted(true);
    const hasSavedMixed =
      !!savedMixedVideoProgress && Object.keys(savedMixedVideoProgress).length > 0;
    // A completed lesson (or one whose server video flag is already set) is
    // grandfathered, so mirror the backend heal: the player must never demand
    // a re-watch of media the server has already excused. Aggregate coverage
    // alone is evidence only once the lesson is marked completed.
    const legacyGrant =
      !!savedVideoCompleted || (isLessonCompleted && savedVideoProgress > 0);
    const legacySeedValue = savedVideoCompleted
      ? 100
      : Math.min(100, Math.max(0, savedVideoProgress));
    const seedGroups =
      mixedVideoGroups.length > 0 && legacyGrant && legacySeedValue > 0;

    if (hasSavedMixed || seedGroups) {
      setMixedContentVideoProgress(prev => {
        const merged = { ...prev };
        if (hasSavedMixed) {
          Object.entries(savedMixedVideoProgress).forEach(([key, cov]) => {
            const idx = Number(key);
            if (Number.isFinite(idx)) merged[idx] = Math.max(merged[idx] || 0, cov);
          });
        }
        // Fill any group the stored map is missing (legacy rows often only
        // hold the first video) so duplicate embeds and distinct videos agree.
        if (seedGroups) {
          for (const group of mixedVideoGroups) {
            for (const idx of group.indices) {
              merged[idx] = Math.max(merged[idx] || 0, legacySeedValue);
            }
          }
        }
        return merged;
      });
    }
  }, [currentLesson?.id, progressLoaded, loadedProgressLessonId, savedVideoProgress, savedVideoCurrentTime, savedVideoDuration, savedVideoCompleted, savedMixedVideoProgress, mixedVideoGroups, isLessonCompleted]);

  // Auto-complete lesson when score threshold is met
  useEffect(() => {
    // Wait for auth to be ready
    if (!isAuthenticated || authLoading || !user) {
      console.log('⏳ Waiting for auth to be ready before attempting auto-completion');
      return;
    }
    
    if (!currentLesson || isLessonCompleted || !checkAutoCompletion) return;
    
    // Prevent multiple simultaneous completion attempts for the same lesson
    if (completionAttemptRef.current === currentLesson.id) {
      console.log('⏭️ Completion already in progress for lesson', currentLesson.id);
      return;
    }
    
    // Check if auto-completion criteria are met
    const shouldAutoComplete = checkAutoCompletion();
    
    if (shouldAutoComplete) {
      console.log('🎯 Auto-completion criteria met, triggering completion...');
      const lessonId = currentLesson.id;

      // Set a timer to attempt completion (give a moment for final progress to save).
      // completionAttemptRef is only marked once the request actually starts
      // (inside the timer). Setting it before scheduling would leave the guard
      // stuck whenever this effect re-ran and its cleanup cancelled the timer
      // before it fired — which happens constantly during active reading, since
      // progress updates re-run this effect. That permanently blocked auto-
      // completion for the lesson.
      const completionTimer = setTimeout(() => {
        completionAttemptRef.current = lessonId;
        void handleAutoLessonCompletion(
          (data) => {
            if (activeLessonIdRef.current !== lessonId) return;
            console.log('✅ Lesson auto-completed:', data);
            // Update lesson completion status
            setLessonCompletionStatus(prev => ({
              ...prev,
              [lessonId]: true
            }));
            // Show celebration
            setShowCelebration(true);
            // Clear the completion attempt ref
            completionAttemptRef.current = null;
          },
          (error) => {
            console.log('❌ Auto-completion failed:', error);
            // Clear the completion attempt ref on error
            completionAttemptRef.current = null;
          }
        ).finally(() => {
          if (activeLessonIdRef.current === lessonId && completionAttemptRef.current === lessonId) {
            completionAttemptRef.current = null;
          }
        });
      }, 500);
      
      return () => {
        clearTimeout(completionTimer);
        // Don't clear completionAttemptRef here as it might be mid-request
      };
    }
  }, [currentLesson, isLessonCompleted, lessonScore, readingProgress, engagementScore, checkAutoCompletion, handleAutoLessonCompletion, isAuthenticated, authLoading, user]);

  // Calculate comprehensive lesson score with dynamic weights based on available assessments
  useEffect(() => {
    const hasQuiz = !!lessonQuiz;
    const hasAssignment = lessonAssignments && lessonAssignments.length > 0;
    
    const calculatedScore = calculateLessonScore({
      readingProgress,
      engagementScore,
      quizScore: currentLessonQuizScore,
      assignmentScore: currentLessonAssignmentScore,
      hasQuiz,
      hasAssignment,
    });
    
    // Round to whole number for consistent display
    setLessonScore(Math.round(calculatedScore));
    console.log('📊 Lesson Score calculated (dynamic weights):', {
      reading: readingProgress,
      engagement: engagementScore,
      quiz: currentLessonQuizScore,
      assignment: currentLessonAssignmentScore,
      hasQuiz,
      hasAssignment,
      total: Math.round(calculatedScore)
    });
  }, [readingProgress, engagementScore, currentLessonQuizScore, currentLessonAssignmentScore, lessonQuiz, lessonAssignments]);

  // Project attached to the current lesson (if any) — drives the Project tab
  const lessonProjectId = useMemo(() => {
    if (!currentLesson?.id) return null;
    const assessments = lessonAssessments[currentLesson.id] || [];
    const projectAssessment = assessments.find((a: any) => a.type === 'project');
    return projectAssessment ? projectAssessment.id : null;
  }, [lessonAssessments, currentLesson?.id]);

  // Update quiz and assignment scores when lesson data changes
  // The quiz score is already loaded with the lessonQuiz object from get_lesson_quiz endpoint
  useEffect(() => {
    if (!currentLesson?.id) return;
    
    // Use quiz score directly from lessonQuiz (already enriched by get_lesson_quiz endpoint)
    if (lessonQuiz) {
      // The backend get_lesson_quiz endpoint returns best_score/current_score from QuizAttempt
      const quizBestScore = lessonQuiz.best_score ?? lessonQuiz.current_score ?? 0;
      setCurrentLessonQuizScore(quizBestScore);
      console.log(`📊 Using quiz score from lesson data: ${quizBestScore}%`, {
        lessonId: currentLesson.id,
        quizId: lessonQuiz.id,
        best_score: lessonQuiz.best_score,
        current_score: lessonQuiz.current_score
      });
    } else {
      setCurrentLessonQuizScore(0);
    }

    // Use assignment scores from lessonAssignments (submission_status already included)
    if (lessonAssignments && lessonAssignments.length > 0) {
      const scores = lessonAssignments.map((assignment: any) => {
        // Check if assignment has submission status with score
        if (assignment.submission_status?.score !== undefined && assignment.submission_status?.score !== null) {
          const score = assignment.submission_status.score;
          const total = assignment.points_possible || 100;
          return (score / total) * 100;
        }
        return 0;
      });
      
      const avgAssignmentScore = scores.length > 0 
        ? scores.reduce((sum, score) => sum + score, 0) / scores.length 
        : 0;
      setCurrentLessonAssignmentScore(avgAssignmentScore);
      console.log(`📊 Using assignment score from lesson data: ${avgAssignmentScore}%`);
    } else {
      setCurrentLessonAssignmentScore(0);
    }
  }, [currentLesson?.id, lessonQuiz, lessonAssignments]);

  // ── Poll for assignment grade updates from backend ──────────────────────
  // When an instructor grades an assignment, this polling detects the new score
  // and updates lessonAssignments, which triggers the score recalculation and
  // auto-completion cascade. Polls every 30s while assignments are ungraded.
  const assignmentStatusKey = useMemo(
    () => lessonAssignments
      .map((assignment: any) => `${assignment.id}:${assignment.submission_status?.score ?? 'null'}:${assignment.submission_status?.status ?? 'null'}`)
      .join('|'),
    [lessonAssignments]
  );

  useEffect(() => {
    if (!currentLesson?.id || !lessonAssignments.length || isLessonCompleted) return;

    const lessonId = currentLesson.id;
    const pollRequestId = ++assignmentPollRequestRef.current;

    // Build a status key from assignments to detect grade changes across closures
    const buildStatusKey = (assignments: any[]) =>
      assignments
        .map((a: any) => `${a.id}:${a.submission_status?.score ?? 'null'}:${a.submission_status?.status ?? 'null'}`)
        .join('|');

    // Initialize the ref with current status
    lastAssignmentStatusRef.current = buildStatusKey(lessonAssignments);

    // Only poll if at least one assignment has been submitted and is awaiting grading
    const hasUngradedAssignments = lessonAssignments.some(
      (a: any) =>
        a.submission_status?.submitted === true &&
        a.submission_status?.status !== 'graded' &&
        (a.submission_status?.score === undefined || a.submission_status?.score === null)
    );

    if (!hasUngradedAssignments) {
      console.log('📋 All assignments graded, stopping grade poll');
      return;
    }

    console.log('📋 Starting assignment grade polling (30s interval)');

    // Clear any existing poll interval before starting a new one
    if (assignmentPollRef.current) {
      clearInterval(assignmentPollRef.current);
    }

    assignmentPollRef.current = setInterval(async () => {
      try {
        const response = await ContentAssignmentService.getLessonAssignments(lessonId);
        if (pollRequestId !== assignmentPollRequestRef.current || activeLessonIdRef.current !== lessonId) return;
        const freshAssignments = response.assignments || [];

        // Use ref-based comparison to avoid stale closure issues
        const newStatusKey = buildStatusKey(freshAssignments);
        const hasChanged = newStatusKey !== lastAssignmentStatusRef.current;

        if (hasChanged) {
          lastAssignmentStatusRef.current = newStatusKey;
          console.log('📋 Assignment grades updated from backend!',
            freshAssignments.map((a: any) => ({
              id: a.id,
              title: a.title,
              status: a.submission_status?.status,
              score: a.submission_status?.score
            }))
          );
          setLessonAssignments(freshAssignments);
        }
      } catch (error) {
        console.warn('⚠️ Failed to poll assignment grades:', error);
      }
    }, 30000);

    return () => {
      if (assignmentPollRef.current) {
        clearInterval(assignmentPollRef.current);
        assignmentPollRef.current = null;
      }
      assignmentPollRequestRef.current += 1;
    };
  }, [currentLesson?.id, assignmentStatusKey, isLessonCompleted]);

  // Sync lesson completion status with lessonCompletionStatus state
  // This effect ensures that when isLessonCompleted changes (from useProgressTracking),
  // we update the sidebar's completion map immediately for instant UI feedback
  useEffect(() => {
    if (currentLesson?.id && isLessonCompleted) {
      setLessonCompletionStatus(prev => {
        // Only update if not already marked as completed to avoid unnecessary re-renders
        if (prev[currentLesson.id] !== true) {
          console.log(`✅ Marking lesson ${currentLesson.id} as completed in sidebar state`);
          return {
            ...prev,
            [currentLesson.id]: true
          };
        }
        return prev;
      });
    }
  }, [currentLesson?.id, isLessonCompleted]);

  // Auto-trigger module unlock when all conditions are met
  // This watches for changes in module score and lesson completion status
  useEffect(() => {
    // Skip if no module scoring data or checkAndUnlockNextModuleRef is not set
    if (!moduleScoring?.cumulativeScore || !checkAndUnlockNextModuleRef.current) return;
    if (!courseData?.course?.modules || !currentModuleId) return;
    
    const passingThreshold = MODULE_PASSING_THRESHOLD;
    const currentScore = moduleScoring.cumulativeScore;
    
    // Check if passing
    if (currentScore >= passingThreshold) {
      // Check if all lessons are completed
      const currentModule = courseData.course.modules.find((m: any) => m.id === currentModuleId);
      if (!currentModule?.lessons) return;
      
      const moduleLessons = currentModule.lessons || [];
      const completedCount = moduleLessons.filter((lesson: any) => 
        lessonCompletionStatus[lesson.id] === true
      ).length;
      
      const allLessonsCompleted = completedCount === moduleLessons.length && moduleLessons.length > 0;
      
      if (allLessonsCompleted) {
        console.log(`🎯 Auto-triggering module unlock: Score ${currentScore.toFixed(1)}% >= ${passingThreshold}%, All ${completedCount}/${moduleLessons.length} lessons completed`);
        
        // Trigger module unlock check with debounce to prevent multiple calls
        const timeoutId = setTimeout(() => {
          if (checkAndUnlockNextModuleRef.current) {
            checkAndUnlockNextModuleRef.current();
          }
        }, 500);
        
        return () => clearTimeout(timeoutId);
      }
    }
  }, [moduleScoring?.cumulativeScore, lessonCompletionStatus, courseData?.course?.modules, currentModuleId]);

  // NOTE: Lesson score calculation is now done in the useEffect above (lines 265-305)
  // with dynamic weights based on available assessments. The old fixed-weight 
  // calculation (40% reading, 30% engagement, 30% quiz) has been removed to avoid
  // conflicting values.

  // Handler for quiz completion
  const handleQuizComplete = useCallback((score: number, passed: boolean) => {
    console.log(`✅ Quiz completed: ${score}% (${passed ? 'passed' : 'failed'})`);
    setCurrentLessonQuizScore(score);
    
    // Track interaction
    trackInteraction('quiz_completed', { 
      quizId: lessonQuiz?.id, 
      score, 
      passed,
      lessonId: currentLesson?.id
    });
    
    // Recalculate module score and refresh sidebar
    if (moduleScoring) {
      moduleScoring.recalculate().then(() => setSidebarProgressTrigger(n => n + 1));
    }
  }, [lessonQuiz?.id, currentLesson?.id, moduleScoring]);

  // Handler for assignment submission
  const handleAssignmentSubmit = useCallback((assignmentId: number, score: number) => {
    console.log(`✅ Assignment ${assignmentId} submitted with score: ${score}%`);
    
    // Update assignment score directly with the provided score
    setCurrentLessonAssignmentScore(score);
    
    // Recalculate module score and check for module unlock
    if (moduleScoring) {
      moduleScoring.recalculate().then(() => {
        setSidebarProgressTrigger(n => n + 1);
        // Check if module can be unlocked after assignment submission
        setTimeout(() => {
          if (checkAndUnlockNextModuleRef.current) {
            checkAndUnlockNextModuleRef.current();
          }
        }, 1500);
      });
    }
  }, [moduleScoring]);

  const handleManualCompletion = useCallback(async () => {
    if (!currentLesson || !currentModuleId) {
      console.error('❌ Cannot complete lesson: missing lesson or module data');
      return;
    }

    try {
      console.log('🎯 Manually marking lesson as complete...');
      
      // First, force save current progress
      await forceSaveProgress();
      
      // Then mark lesson as complete via API
      const timeSpentSeconds = Math.floor(timeSpent);
      const result = await StudentApiService.completeLesson(currentLesson.id, {
        time_spent: timeSpentSeconds,
        reading_progress: readingProgress,
        engagement_score: engagementScore,
        scroll_progress: scrollProgress,
        completion_method: 'manual'
      });

      // The completion endpoint can return 202 with saved progress while
      // requirements are still unmet. Never promote that response to a local
      // completed state.
      if (!result?.completed) {
        if (typeof result?.current_scores?.lesson_score === 'number') {
          setLessonScore(result.current_scores.lesson_score);
        }
        return;
      }
      
      console.log('✅ Lesson marked as complete:', result);
      
      // Update the authoritative completion state first. This gates the
      // next-lesson navigation button (disabled={!hasNextLesson ||
      // !isLessonCompleted}); the sidebar map below is only a convenience
      // view and is also synced from this state.
      setIsLessonCompleted(true);
      
      // Update local state
      setLessonCompletionStatus(prev => ({
        ...prev,
        [currentLesson.id]: true
      }));
      
      // Update quiz completion status for sidebar
      setQuizCompletionStatus(prev => ({
        ...prev,
        [currentLesson.id]: {
          score: lessonScore,
          completed: true,
          passed: lessonScore >= LESSON_PASSING_THRESHOLD
        }
      }));
      
      // Recalculate module score
      if (moduleScoring) {
        await moduleScoring.recalculate();
      }
      
      // Show celebration
      setShowCelebration(true);
      
      // Check if module can be unlocked
      autoAdvanceTimeoutRef.current = setTimeout(() => {
        if (checkAndUnlockNextModuleRef.current) {
          checkAndUnlockNextModuleRef.current();
        }
      }, 1000);
    } catch (error) {
      console.error('❌ Error manually completing lesson:', error);
    }
  }, [currentLesson, currentModuleId, timeSpent, readingProgress, engagementScore, scrollProgress, lessonScore, moduleScoring, forceSaveProgress, setIsLessonCompleted]);

  // Video progress handlers (for main video lessons only)
  const handleVideoProgress = useCallback((progress: number, currentTime?: number, duration?: number) => {
    // Only update for main video lessons, not mixed content
    if (currentLesson?.content_type === 'video') {
      // Coverage is monotonic: a mount-time zero report (or an older async
      // report) must never regress a newer persisted value.
      setVideoProgress(prev => Math.max(prev, Number.isFinite(progress) ? progress : 0));
      // Resume position: only accept real telemetry so a zero report cannot
      // wipe the saved position used for "continue watching".
      if (currentTime !== undefined && currentTime > 0) setVideoCurrentTime(currentTime);
      if (duration !== undefined && duration > 0) setVideoDuration(duration);
    }
  }, [currentLesson?.content_type, currentLesson?.id]);

  const handleVideoComplete = useCallback(() => {
    // Only update for main video lessons, not mixed content
    if (currentLesson?.content_type === 'video') {
      setVideoCompleted(true);
    }
  }, [currentLesson?.content_type]);

  // Mixed content video progress handlers
  const handleMixedContentVideoProgress = useCallback((videoIndex: number, progress: number) => {
    setMixedContentVideoProgress(prev => {
      const updated = { ...prev, [videoIndex]: Math.max(prev[videoIndex] || 0, progress) };
      return updated;
    });
  }, []);

  const handleMixedContentVideoComplete = useCallback((videoIndex: number) => {
    setMixedContentVideosCompleted(prev => new Set([...prev, videoIndex]));
  }, []);

  // Derive honest shared videoProgress (average across every declared video)
  // and the lesson's videoCompleted flag from the per-index coverage map, so
  // they can never disagree with the mixed-video reality.
  useEffect(() => {
    if (mixedVideoGroups.length === 0) return;
    const clamp = (value: number) => Math.max(0, Math.min(100, value));
    // Average the best coverage of each DISTINCT video (duplicate embeds of
    // the same URL share coverage) so this derived value matches the backend.
    const groupCoverage = mixedVideoGroups.map((group) =>
      group.indices.reduce(
        (best, idx) => Math.max(best, clamp(mixedContentVideoProgress[idx] || 0)),
        0
      )
    );
    const total = groupCoverage.length;
    const sum = groupCoverage.reduce((acc, value) => acc + value, 0);
    setVideoProgress(sum / total);
    const allWatched = groupCoverage.every(
      (value) => value >= VIDEO_WATCH_COMPLETE_THRESHOLD
    );
    if (allWatched) setVideoCompleted(true);
  }, [mixedVideoGroups, mixedContentVideoProgress]);

  // Helper function to check if lesson can be manually completed
  const canManuallyComplete = useCallback(() => {
    // Already completed
    if (isLessonCompleted) return false;

    // Video requirement: unwatched lesson videos block completion even when
    // every score threshold is already satisfied (backend enforces the same
    // rule, this keeps the button state honest).
    if (hasUnwatchedVideo) return false;

    // The backend requires an overall lesson score of 80%.
    if (lessonScore < LESSON_PASSING_THRESHOLD) return false;
    
    // Check quiz requirement if quiz exists
    if (lessonQuiz) {
      const quizScore = lessonQuiz.best_score ?? lessonQuiz.current_score ?? 0;
      const passingScore = lessonQuiz.passing_score || DEFAULT_QUIZ_PASSING_THRESHOLD;
      if (quizScore < passingScore) return false;
    }
    
    // Check assignment requirements if assignments exist
    if (lessonAssignments && lessonAssignments.length > 0) {
      const allAssignmentsGraded = lessonAssignments.every((assignment: any) => {
        const score = assignment.submission_status?.score;
        if (score === undefined || score === null) return false;
        const total = assignment.points_possible || 100;
        const percentage = (score / total) * 100;
        return percentage >= (assignment.passing_score || ASSIGNMENT_PASSING_THRESHOLD);
      });
      if (!allAssignmentsGraded) return false;
    }
    
    return true;
  }, [isLessonCompleted, hasUnwatchedVideo, lessonScore, lessonQuiz, lessonAssignments]);

  // Helper function to close celebration and check for module unlock
  const closeCelebration = useCallback(() => {
    setShowCelebration(false);
    if (autoAdvanceTimeoutRef.current) {
      clearTimeout(autoAdvanceTimeoutRef.current);
      autoAdvanceTimeoutRef.current = null;
    }
    
    // Check if module can be unlocked after celebration closes
    // Small delay to ensure lesson completion status is updated
    autoAdvanceTimeoutRef.current = setTimeout(() => {
      if (checkAndUnlockNextModuleRef.current) {
        checkAndUnlockNextModuleRef.current();
      }
    }, 500);
  }, []);

  // Load lesson content including quizzes and assignments
  const loadLessonContent = useCallback(async (lessonId: number) => {
    if (!lessonId) return;
    const requestId = ++contentRequestRef.current;
    setContentLoading(true);
    setQuizLoadError(null);
    setAssignmentLoadError(null);
    
    try {
      console.log(`🔄 Loading content for lesson ${lessonId}...`);

      const [quizResult, assignmentsResult] = await Promise.allSettled([
        ContentAssignmentService.getLessonQuiz(lessonId),
        ContentAssignmentService.getLessonAssignments(lessonId),
      ]);

      // A slower response from a lesson the learner left must not replace the
      // current lesson's assessments.
      if (requestId !== contentRequestRef.current) return;

      const quizResponse = quizResult.status === 'fulfilled'
        ? quizResult.value
        : { lesson: null, quiz: null, quizzes: [] };
      const assignmentsResponse = assignmentsResult.status === 'fulfilled'
        ? assignmentsResult.value
        : { lesson: null, assignments: [] };

      if (quizResult.status === 'rejected') {
        const errorMessage = quizResult.reason?.response?.data?.message || quizResult.reason?.message || 'Quiz could not be loaded.';
        console.error('❌ Failed to load lesson quiz:', quizResult.reason);
        setQuizLoadError(errorMessage);
      }
      if (assignmentsResult.status === 'rejected') {
        const errorMessage = assignmentsResult.reason?.response?.data?.message || assignmentsResult.reason?.message || 'Assignments could not be loaded.';
        console.error('❌ Failed to load lesson assignments:', assignmentsResult.reason);
        setAssignmentLoadError(errorMessage);
      }
      
      console.log('✅ Loaded lesson content:', { 
        quizAvailable: !!quizResponse.quiz, 
        quizCount: quizResponse.quizzes?.length || 0,
        assignmentCount: assignmentsResponse.assignments?.length || 0,
        quizDetails: quizResponse.quiz ? {
          id: quizResponse.quiz.id,
          title: quizResponse.quiz.title,
          questionsCount: quizResponse.quiz.questions?.length || 0
        } : null
      });
      
      // Set the primary quiz (first one) for backward compatibility
      setLessonQuiz(quizResponse.quiz);
      setLessonAssignments(assignmentsResponse.assignments || []);
      
      // Build assessments data for sidebar
      const assessments: any[] = [];
      
      // Handle multiple quizzes from the 'quizzes' array
      const quizzesToDisplay = quizResponse.quizzes && quizResponse.quizzes.length > 0 
        ? quizResponse.quizzes 
        : (quizResponse.quiz ? [quizResponse.quiz] : []);
      
      quizzesToDisplay.forEach((quiz: any) => {
        assessments.push({
          id: quiz.id,
          title: quiz.title || 'Quiz',
          type: 'quiz',
          status: quiz.completed ? 'completed' : 'pending',
          dueDate: quiz.due_date
        });
      });
      
      if (assignmentsResponse.assignments && assignmentsResponse.assignments.length > 0) {
        assignmentsResponse.assignments.forEach((assignment: any) => {
          assessments.push({
            id: assignment.id,
            title: assignment.title || 'Assignment',
            type: 'assignment',
            status: assignment.status || 'pending',
            dueDate: assignment.due_date
          });
        });
      }
      
      // Update assessments map. Preserve any project entries already placed on
      // this lesson — projects are merged in separately (see the course-projects
      // effect) and must survive this quizzes/assignments replacement.
      setLessonAssessments(prev => {
        const existing = prev[lessonId] || [];
        const existingProjects = existing.filter((a: any) => a.type === 'project');
        const merged = [
          ...assessments,
          ...existingProjects.filter(
            (p: any) => !assessments.some((a: any) => a.id === p.id && a.type === p.type)
          ),
        ];
        return {
          ...prev,
          [lessonId]: merged
        };
      });
      
      // Mark content as loaded for this lesson
      setContentLoadedForLesson(lessonId);
    } catch (error) {
      console.error('Error loading lesson content:', error);
      if (requestId === contentRequestRef.current) {
        setQuizLoadError('Interactive content could not be loaded. Try again.');
        setAssignmentLoadError('Interactive content could not be loaded. Try again.');
      }
    } finally {
      if (requestId === contentRequestRef.current) setContentLoading(false);
    }
  }, []);

  // Reload lesson content (useful after quiz submission)
  const reloadLessonContent = useCallback(() => {
    if (currentLesson?.id) {
      console.log('🔄 Reloading lesson content...');
      loadLessonContent(currentLesson.id);
    }
  }, [currentLesson?.id, loadLessonContent]);

  // Check for badge eligibility
  const checkBadgeEligibility = useCallback(async () => {
    if (!courseData?.course) return;

    try {
      const progressData = await StudentApiService.getCourseProgress(courseId);
      const completedLessons = progressData.lessons_completed || 0;
      
      if (completedLessons > 0 && completedLessons % 3 === 0) {
        const newBadges = await StudentApiService.checkEarnedBadges(courseId);
        if (newBadges.length > 0) {
          setNewBadgesEarned(prev => [...prev, ...newBadges.map((b: any) => b.name)]);
        }
      }
    } catch (error) {
      console.error('Error checking badge eligibility:', error);
    }
  }, [courseData, courseId]);

  // Fetch lesson completion status for all lessons
  const fetchLessonCompletionStatus = useCallback(async () => {
    if (!courseData?.modules && !courseData?.course?.modules) return;
    const requestId = ++lessonCompletionRequestRef.current;

    try {
      const completionMap: { [lessonId: number]: boolean } = {};
      const courseModules = courseData?.course?.modules || [];

      // Always initialize every lesson as incomplete so a partial response
      // cannot leave stale statuses or make the sidebar omit lessons.
      courseModules.forEach((module: any) => {
        (module.lessons || []).forEach((lesson: any) => {
          completionMap[lesson.id] = false;
        });
      });

      // Use the lesson-level records returned with the course response when
      // available. They include both completed and non-completed lessons.
      if (courseData.modules && Array.isArray(courseData.modules) && courseData.modules.length > 0) {
        console.log('📊 Using completion data from backend progress_data.modules');

        courseData.modules.forEach((moduleData: any) => {
          const lessonsProgress = moduleData.lessons_completed || moduleData.lessons || [];
          lessonsProgress.forEach((lesson: any) => {
            completionMap[lesson.id] = lesson.completed === true;
          });
        });

        if (requestId !== lessonCompletionRequestRef.current) return;
        setLessonCompletionStatus(completionMap);
        console.log('📊 Loaded completion status from backend:', completionMap);
        return;
      }
      
      // FALLBACK: If progress data not available, fetch individually
      // This is less efficient but works as a backup
      const modules = courseModules;
      if (modules.length === 0) return;
      
      console.log('⚠️ Falling back to individual lesson progress fetching');
      
      // Initialize all lessons as not completed
      modules.forEach((module: any) => {
        module.lessons?.forEach((lesson: any) => {
          completionMap[lesson.id] = false;
        });
      });

      // Try to fetch lesson progress for each lesson
      const progressPromises = modules.flatMap((module: any) =>
        (module.lessons || []).map(async (lesson: any) => {
          try {
            const progress = await StudentApiService.getLessonProgress(lesson.id);
            // Only the backend completion flags represent true completion.
            // Reading progress reaching 100% alone is not sufficient because
            // quizzes, assignments, and the overall lesson score may remain.
            const lessonProgress = progress.progress || progress;
            if (progress.auto_completed === true || lessonProgress.completed === true) {
              completionMap[lesson.id] = true;
              console.log(`✅ Lesson ${lesson.id} (${lesson.title}) marked as completed from DB`);
            }
          } catch (error: any) {
            // If API fails with 404, lesson has no progress yet (not completed)
            // Any other error should be logged but not break the flow
            if (error?.response?.status !== 404) {
              console.warn(`Failed to fetch progress for lesson ${lesson.id}:`, error?.message);
            }
            completionMap[lesson.id] = false;
          }
        })
      );

      await Promise.all(progressPromises);
      if (requestId !== lessonCompletionRequestRef.current) return;
      console.log('📊 Fetched lesson completion status:', completionMap);
      setLessonCompletionStatus(completionMap);
    } catch (error) {
      if (requestId !== lessonCompletionRequestRef.current) return;
      console.error('Error fetching lesson completion status:', error);
    }
  }, [courseData?.modules, courseData?.course?.modules]);

  // Check course completion
  const checkCourseCompletion = useCallback(async () => {
    if (!courseData?.course) return;
    try {
      // Authoritative backend completion decision (published modules only,
      // module-level completed status + weighted scores). Never infer
      // completion from client-side lesson counting.
      const state = await StudentApiService.getCourseCompletionState(courseId);
      const completion = {
        totalLessons: state.total_modules,
        completedLessons: state.completed_modules,
        totalQuizzes: 0,
        completedQuizzes: 0,
        totalAssignments: 0,
        completedAssignments: 0,
        overallScore: state.overall_score,
        // Course-level overall score uses the canonical threshold reported
        // by the backend (CERTIFICATE threshold, 70 — lesson completion is
        // 80). Never computed client-side.
        passingThreshold: state.certificate_passing_threshold ?? CERTIFICATE_PASSING_THRESHOLD
      };
      setCourseCompletion(completion);

      // Certificate eligibility (score + content + final assessment) comes
      // from the SAME backend evaluation — generation only fires when the
      // backend says eligible, never on content completion alone. The old
      // client-side fallback inferred eligibility from score alone and
      // skipped the final-assessment rule, so it must not reappear.
      const eligible = state.certificate_eligible === true;

      if (state.course_completed && !eligible && !certificateIssuedRef.current) {
        certificateIssuedRef.current = true; // explain once, don't re-fire
        const reasons = state.certificate_next_steps?.length
          ? state.certificate_next_steps
          : ['Meet the remaining certificate requirements to receive your certificate.'];
        setCertificateBlockedMessage(
          `Course complete — certificate pending: ${reasons.join('; ')}`
        );
        console.warn(
          'Certificate blocked after course completion:',
          state.certificate_missing_requirements
        );
      }

      if (eligible && !certificateIssuedRef.current) {
        certificateIssuedRef.current = true;
        try {
          const certificateResponse = await StudentApiService.generateCertificate(courseId);
          if (certificateResponse.success) {
            setShowCertificateNotification(true);
            setTimeout(() => setShowCertificateNotification(false), 5000);
          } else {
            // Do NOT flip the ref back — that re-fires generation on every
            // completion-state refresh. Only transient network errors retry
            // (via a full page reload / new session).
            console.error('Certificate generation rejected:', certificateResponse.message);
          }
        } catch (error: any) {
          // 409/duplicate responses mean the certificate already exists —
          // treat as success without re-issuing
          if (error?.response?.status === 409) {
            setShowCertificateNotification(true);
            setTimeout(() => setShowCertificateNotification(false), 5000);
          } else {
            console.error('Error generating certificate:', error);
          }
        }
      }
    } catch (error) {
      console.error('Error checking course completion:', error);
    }
  }, [courseData, courseId]);

  // Check if current lesson requires video completion
  const requiresVideoCompletion = currentLesson?.content_type === 'video';
  const canNavigateNext = !requiresVideoCompletion || videoCompleted || isLessonCompleted;

  // Auto-advance to next lesson
  const autoAdvanceToNextLesson = useCallback(() => {
    if (!courseData?.course?.modules || !currentLesson || !isLessonCompleted) return;
    
    const currentModule = courseData.course.modules.find((m: any) => m.id === currentModuleId);
    if (!currentModule?.lessons) return;
    
    const currentLessonIndex = currentModule.lessons.findIndex((l: any) => l.id === currentLesson.id);
    const nextLesson = currentModule.lessons[currentLessonIndex + 1];
    
    if (nextLesson) {
      handleLessonSelect(nextLesson.id, currentModuleId!);
      // Scroll handled in handleLessonSelect
    } else {
      const moduleIndex = courseData.course.modules.findIndex((m: any) => m.id === currentModuleId);
      const nextModule = courseData.course.modules[moduleIndex + 1];
      if (nextModule && nextModule.lessons?.[0]) {
        // L-1: call the real backend unlock (checks scores, writes
        // ModuleProgress, unlocks successor) BEFORE any celebration or
        // navigation — a local toast alone leaves the module locked
        // server-side while the UI pretends it opened.
        const runUnlock = async () => {
          try {
            if (checkAndUnlockNextModuleRef.current) {
              await checkAndUnlockNextModuleRef.current(true);
            } else {
              await EnhancedModuleUnlockService.attemptModuleUnlock(nextModule.id);
              handleModuleUnlock(nextModule.title || 'Next Module');
            }
          } catch (err) {
            console.warn('Auto-advance unlock failed:', err);
          }
          const nextLessonId = nextModule.lessons?.[0]?.id;
          if (nextLessonId) {
            handleLessonSelect(nextLessonId, nextModule.id);
          }
        };
        runUnlock();
      }
    }
  }, [courseData, currentLesson, currentModuleId, isLessonCompleted]);

  // Enhanced scroll tracking
  useEffect(() => {
    const handleScroll = () => {
      if (showCelebration) return;
      updateReadingProgress();
    };
    
    const element = contentRef.current;
    
    if (element) {
      element.addEventListener('scroll', handleScroll, { passive: true });
      
      setTimeout(() => {
        if (!showCelebration) {
          updateReadingProgress();
        }
      }, 1000);
      
      return () => element.removeEventListener('scroll', handleScroll);
    }
  }, [updateReadingProgress, showCelebration]);

  // Prevent body scroll when modal is open
  useEffect(() => {
    if (showCelebration) {
      const scrollY = window.scrollY;
      
      document.body.style.overflow = 'hidden';
      document.body.style.position = 'fixed';
      document.body.style.top = `-${scrollY}px`;
      document.body.style.width = '100%';
      
      return () => {
        document.body.style.overflow = '';
        document.body.style.position = '';
        document.body.style.top = '';
        document.body.style.width = '';
        window.scrollTo(0, scrollY);
      };
    }
  }, [showCelebration]);

  // Set mounted state on client side
  useEffect(() => {
    setMounted(true);
  }, []);

  // Load quiz attempt scores from database for sidebar display
  // This ensures lesson assessment scores are real data from the DB, not just defaults.
  // The lesson-quiz endpoint already enriches each quiz with the student's
  // best_score / attempts_used / blocked_due_to_violation, so no extra
  // /assessments/* round-trip is needed (those endpoints do not exist).
  useEffect(() => {
    const loadQuizAttempts = async () => {
      if (!courseData?.course?.modules) return;
      
      try {
        const allLessons = courseData.course.modules.flatMap((module: any) => module.lessons || []);
        const quizStatusMap: { [quizId: number]: { completed: boolean; score: number; passed: boolean } } = {};
        
        // Fetch quiz data for lessons with quizzes
        await Promise.all(
          allLessons.map(async (lesson: any) => {
            try {
              // Get lesson quiz (if exists) — already includes best_score/attempts_used
              const quizData = await ContentAssignmentService.getLessonQuiz(lesson.id).catch(() => ({ quiz: null }));
              
              if (quizData.quiz) {
                const quiz = quizData.quiz;
                const passingScore = quiz.passing_score || DEFAULT_QUIZ_PASSING_THRESHOLD;
                const bestScore = quiz.best_score ?? null;

                if (bestScore !== null) {
                  quizStatusMap[quiz.id] = {
                    completed: true,
                    score: bestScore,
                    passed: bestScore >= passingScore
                  };
                } else {
                  // No attempts yet — record an explicit not-completed state
                  quizStatusMap[quiz.id] = {
                    completed: false,
                    score: 0,
                    passed: false
                  };
                }
              }
            } catch (error) {
              console.warn(`Failed to load quiz for lesson ${lesson.id}:`, error);
            }
          })
        );
        
        // Update state with all quiz scores from DB
        if (Object.keys(quizStatusMap).length > 0) {
          setQuizCompletionStatus(prev => ({
            ...prev,
            ...quizStatusMap
          }));
          console.log('✅ Loaded quiz attempt scores from database:', quizStatusMap);
        }
      } catch (error) {
        console.error('Failed to load quiz attempts:', error);
      }
    };
    
    loadQuizAttempts();
  }, [courseData?.course?.modules]);

  // Load content when lesson changes
  useEffect(() => {
    if (currentLesson?.id) {
      loadLessonContent(currentLesson.id);
    }
  }, [currentLesson?.id, loadLessonContent]);

  // Clear auto-advance timeout when changing lessons
  useEffect(() => {
    if (currentLesson) {
      setShowCelebration(false);
      
      if (autoAdvanceTimeoutRef.current) {
        clearTimeout(autoAdvanceTimeoutRef.current);
        autoAdvanceTimeoutRef.current = null;
      }
    }
  }, [currentLesson?.id]);

  // Load course data
  useEffect(() => {
    if (authLoading || !isAuthenticated || !courseId) return;

    const fetchCourseData = async () => {
      const requestId = ++courseRequestRef.current;
      try {
        setLoading(true);
        setError(null);
        
        const response = await StudentApiService.getCourseDetails(courseId, viewAsStudent);
        if (requestId !== courseRequestRef.current) return;
        
        // ENHANCED: Extract both course data and progress data from response
        // Backend returns: { success, course, progress: { modules }, current_lesson, enrollment }
        const enhancedResponse = {
          ...response,
          modules: response.progress?.modules || [] // Include progress modules with completion data
        };
        
        setCourseData(enhancedResponse);
        console.log('📦 Course data loaded with progress:', {
          courseTitle: response.course?.title,
          moduleCount: response.progress?.modules?.length || 0,
          hasProgressData: !!response.progress
        });
        
        // Priority order for setting current lesson:
        // 1. Explicit lesson deep link
        // 2. Server-persisted current lesson
        // 3. Most recently saved partial/first incomplete lesson
        // 4. Local storage and finally the first lesson
        
        let lessonToSet = null;
        let moduleIdToSet = null;
        const isAccessibleInResponse = (moduleId: number) => {
          if (viewAsStudent) return true;
          const moduleIndex = response.course?.modules?.findIndex((module: any) => module.id === moduleId) ?? -1;
          if (moduleIndex === 0) return true;
          const progressModule = response.progress?.modules?.find(
            (entry: any) => (entry.module?.id || entry.id) === moduleId
          );
          const status = progressModule?.progress?.status || progressModule?.status;
          return typeof status === 'string' && status !== 'locked';
        };

        // URL deep links are explicit and win over resume heuristics. This
        // makes shared lesson/tab links deterministic after a reload.
        const routeParams = new URLSearchParams(window.location.search);
        const requestedLessonId = Number(routeParams.get('lesson') || routeParams.get('lesson_id'));
        const requestedTab = routeParams.get('tab') as ViewMode | null;
        // `assessment` is a legacy route value; the rendered UI now exposes
        // quiz and assignment tabs separately, so never deep-link to a blank
        // unrendered tab.
        const allowedTabs: ViewMode[] = ['content', 'notes', 'quiz', 'assignments', 'project'];
        if (requestedTab && allowedTabs.includes(requestedTab)) {
          setCurrentViewMode(requestedTab);
        } else if (requestedTab === 'assessment') {
          setCurrentViewMode('content');
        }
        let requestedLessonLocked = false;
        if (requestedLessonId && response.course?.modules) {
          for (const module of response.course.modules) {
            const requestedLesson = module.lessons?.find((lesson: any) => lesson.id === requestedLessonId);
            if (requestedLesson) {
              const progressModule = response.progress?.modules?.find(
                (entry: any) => (entry.module?.id || entry.id) === module.id
              );
              const requestedStatus = progressModule?.progress?.status || progressModule?.status;
              if (viewAsStudent || isAccessibleInResponse(module.id) || requestedStatus === 'completed') {
                lessonToSet = requestedLesson;
                moduleIdToSet = module.id;
              } else {
                // Deep link targets a locked lesson: fall back to the resume
                // path below and tell the learner why (never fail silently).
                requestedLessonLocked = true;
              }
              break;
            }
          }
        }
        if (requestedLessonLocked && !lessonToSet) {
          setNavError('The lesson from that link is still locked. Open the first available lesson to continue — your progress is safe.');
        }
        
        // 1. Resume the server-persisted lesson first. This is authoritative
        // when a learner has partial progress and is more useful than the
        // first-uncompleted fallback.
        const serverCurrentLessonId =
          response.current_lesson_id ??
          response.progress?.current_lesson_id ??
          response.current_lesson?.id;
        if (!lessonToSet && serverCurrentLessonId && response.course?.modules) {
          console.log('🔍 Resuming current lesson from API:', serverCurrentLessonId);
          
          for (const module of response.course.modules) {
            const lesson = module.lessons?.find((l: any) => l.id === serverCurrentLessonId);
            if (lesson && isAccessibleInResponse(module.id)) {
              lessonToSet = lesson;
              moduleIdToSet = module.id;
              console.log('✅ Resumed lesson:', lesson.title);
              break;
            }
          }
        }
        
        // 2. Try to find the first uncompleted lesson from backend progress
        // data when there is no saved server-side position yet.
        if (!lessonToSet && response.progress?.modules && response.progress.modules.length > 0) {
          console.log('🔍 Searching for first uncompleted lesson in progress data...');

          for (const moduleData of response.progress.modules) {
            const lessonsProgress = moduleData.lessons_completed || moduleData.lessons || [];
            const moduleInfo = moduleData.module || moduleData;
            const uncompletedLesson = lessonsProgress.find((lesson: any) => !lesson.completed);

            if (uncompletedLesson) {
              const fullModule = response.course?.modules?.find((m: any) => m.id === moduleInfo.id);
              const fullLesson = fullModule?.lessons?.find((l: any) => l.id === uncompletedLesson.id);
              if (fullModule && fullLesson && isAccessibleInResponse(moduleInfo.id)) {
                lessonToSet = fullLesson;
                moduleIdToSet = moduleInfo.id;
                console.log('✅ Found first uncompleted lesson:', fullLesson.title, 'in module:', fullModule.title);
                break;
              }
            }
          }
        }

        // 3. Try to restore from localStorage
        if (!lessonToSet) {
          const savedProgress = loadLastLesson(courseId);
          if (savedProgress && response.course?.modules) {
            console.log('🔍 Checking localStorage for saved lesson:', savedProgress.lessonId);
            
            // Verify that the saved lesson still exists and its module is accessible.
            const moduleWithLesson = response.course.modules.find((module: any) => 
              module.id === savedProgress.moduleId && 
              module.lessons?.some((lesson: any) => lesson.id === savedProgress.lessonId)
            );
            
            if (moduleWithLesson) {
              const lesson = moduleWithLesson.lessons.find((l: any) => l.id === savedProgress.lessonId);
              if (lesson && isAccessibleInResponse(savedProgress.moduleId)) {
                lessonToSet = lesson;
                moduleIdToSet = savedProgress.moduleId;
                console.log('✅ Restored lesson from localStorage:', lesson.title);
              }
            }
          }
        }
        
        // 4. Final fallback to first lesson
        if (!lessonToSet && response.course?.modules?.[0]?.lessons?.[0]) {
          lessonToSet = response.course.modules[0].lessons[0];
          moduleIdToSet = response.course.modules[0].id;
          console.log('✅ Using first lesson as fallback:', lessonToSet.title);
        }
        
        if (lessonToSet && moduleIdToSet) {
          setCurrentLesson(lessonToSet);
          setCurrentModuleId(moduleIdToSet);
          // Save this as the current position
          saveLastLesson(courseId, lessonToSet.id, moduleIdToSet);
        }

      } catch (err: any) {
        if (requestId !== courseRequestRef.current) return;
        console.error('Failed to fetch course data:', err);
        // Handle 402 Payment Required and 403 Cohort Not Started
        const status = err.response?.status;
        if (status === 402 || status === 403) {
          const data = err.response?.data || {};
          setError(data.error || data.message || 'Access restricted');
          setPaymentInfo(data);
        } else {
          setError(err.response?.data?.error || err.message || 'Failed to load course');
        }
      } finally {
        if (requestId === courseRequestRef.current) setLoading(false);
      }
    };

    fetchCourseData();
  }, [courseId, isAuthenticated, authLoading, viewAsStudent]);

  // Keep the current route shareable, and make the browser's Back button
  // step back through lessons.
  //  - the very first sync (URL has no ?lesson yet) REPLACES, so Back still
  //    leaves the player instead of pointing at nothing;
  //  - a lesson CHANGE pushes a real history entry, so Back/Forward walks the
  //    lessons (the popstate listener above replays it);
  //  - tab switches REPLACE, so flipping between content/notes/quiz doesn't
  //    bury the history stack under entries nobody wants.
  useEffect(() => {
    if (!currentLesson?.id || typeof window === 'undefined') return;
    const url = new URL(window.location.href);
    const nextLesson = String(currentLesson.id);
    const nextTab = currentViewMode;
    const currentLessonParam = url.searchParams.get('lesson');
    if (currentLessonParam === nextLesson && url.searchParams.get('tab') === nextTab) return;

    url.searchParams.set('lesson', nextLesson);
    url.searchParams.set('tab', nextTab);

    const isLessonChange = currentLessonParam !== null && currentLessonParam !== nextLesson;
    window.history[isLessonChange ? 'pushState' : 'replaceState']({}, '', url.toString());
  }, [currentLesson?.id, currentViewMode]);

  // Fetch lesson completion status when course data is loaded
  useEffect(() => {
    if (courseData?.course?.modules) {
      fetchLessonCompletionStatus();
    }
  }, [courseData?.course?.modules, fetchLessonCompletionStatus]);

  // ── Fetch projects and map them to the last lesson of their assigned module ──
  useEffect(() => {
    const loadProjectsIntoSidebar = async () => {
      if (!courseData?.course?.modules || !courseData?.course) return;
      
      try {
        const modules = courseData.course.modules;
        if (!modules || modules.length === 0) return;
        
        const response = await ContentAssignmentService.getCourseProjects(courseId);
        const projects = response.projects || [];
        
        if (projects.length === 0) return;
        
        console.log('📦 Loading course projects into sidebar:', projects.map((p: any) => ({
          id: p.id,
          title: p.title,
          module_ids: p.module_ids
        })));
        
        const projectAssessments: { [lessonId: number]: any[] } = {};
        
        projects.forEach((project: any) => {
          const moduleIds: number[] = project.module_ids || [];
          
          // Determine which modules this project should surface on:
          // - Assigned to specific modules → the last lesson of EACH covered module
          // - Whole-course project (no module_ids) → the last lesson of the final module
          let targetModules: any[] = [];
          if (moduleIds.length > 0) {
            const idSet = new Set(moduleIds);
            // Iterate in course order so placement stays deterministic
            targetModules = modules.filter((m: any) => idSet.has(m.id));
          } else {
            const lastModule = modules[modules.length - 1];
            targetModules = lastModule ? [lastModule] : [];
          }
          
          targetModules.forEach((targetModule) => {
            if (!targetModule?.lessons || targetModule.lessons.length === 0) return;
            
            // Place on the LAST lesson of this module
            const lastLesson = targetModule.lessons[targetModule.lessons.length - 1];
            
            if (!projectAssessments[lastLesson.id]) {
              projectAssessments[lastLesson.id] = [];
            }
            
            // Skip if this project was already placed on this lesson (re-run safety)
            const alreadyAdded = projectAssessments[lastLesson.id].some(
              (a: any) => a.id === project.id && a.type === 'project'
            );
            if (!alreadyAdded) {
              projectAssessments[lastLesson.id].push({
                id: project.id,
                title: project.title || 'Project',
                type: 'project',
                status: 'pending',
                dueDate: project.due_date,
                points_possible: project.points_possible
              });
            }
            
            console.log(`📍 Placed project "${project.title}" on module "${targetModule.title}" > lesson "${lastLesson.title}"`);
          });
        });
        
        // Merge with existing lesson assessments (idempotent: never duplicate a
        // project that is already present on a lesson)
        setLessonAssessments(prev => {
          const merged = { ...prev };
          Object.keys(projectAssessments).forEach(lessonIdStr => {
            const lessonId = Number(lessonIdStr);
            const existing = merged[lessonId] || [];
            const newOnes = projectAssessments[lessonId].filter(
              (na: any) => !existing.some((ea: any) => ea.id === na.id && ea.type === na.type)
            );
            merged[lessonId] = [...existing, ...newOnes];
          });
          return merged;
        });
        
      } catch (error) {
        console.warn('⚠️ Failed to load course projects for sidebar:', error);
      }
    };
    
    loadProjectsIntoSidebar();
  }, [courseData?.course?.modules, courseData?.course, courseId]);

  // Get module status. Memoised because the sidebar and the lesson controls
  // both receive it; a new function identity on every render re-renders the
  // whole navigation tree.
  const getModuleStatus = useCallback((moduleId: number): ModuleStatus => {
    const canAccess = progressiveLearning?.canAccessModule(moduleId);
    const progressStatus = progressiveLearning?.getModuleStatus(moduleId);

    if (progressiveLearning && canAccess) {
      return (progressStatus?.status as ModuleStatus) || 'locked';
    }
    return 'locked';
  }, [progressiveLearning]);

  // Enhanced lesson selection with loading states, error handling, and accessibility
  const handleLessonSelect = useCallback(async (lessonId: number, moduleId: number) => {
    // Prevent duplicate navigation only. Content requests are stale-safe, so
    // learners can switch lessons while the previous request is still loading.
    if (currentLesson?.id === lessonId) {
      console.warn('⚠️ Navigation blocked: already on this lesson');
      return;
    }

    const courseModules = courseData?.course?.modules || courseData?.modules || [];
    if (courseModules) {
      const allLessons = courseModules.flatMap((module: any) => module.lessons || []);
      const lesson = allLessons.find((l: any) => l.id === lessonId);
      
      if (!lesson) {
        console.error('❌ Target lesson not found:', lessonId);
        setNavError('That lesson could not be found in this course. Refresh the page if the problem continues.');
        return;
      }

      // Check if lesson is accessible
      const targetModule = courseModules.find((m: any) => m.id === moduleId);
      if (!targetModule) {
        console.error('❌ Target module not found:', moduleId);
        return;
      }

      const targetModuleIndex = courseModules.findIndex((m: any) => m.id === moduleId);
      const targetIsCompleted = lessonCompletionStatus[lessonId] === true;
      const targetModuleStatus = getModuleStatus(moduleId);
      const canAccessTarget = viewAsStudent ||
        targetIsCompleted ||
        targetModuleIndex === 0 ||
        moduleId === currentModuleId ||
        targetModuleStatus !== 'locked';

      if (!canAccessTarget) {
        // Recoverable: keep the player shell and explain why the lesson is locked.
        const previousModule = targetModuleIndex > 0 ? courseModules[targetModuleIndex - 1] : null;
        setNavError(
          previousModule
            ? `“${lesson.title}” is locked. Complete module “${previousModule.title}” to unlock it.`
            : `“${lesson.title}” is locked. Complete the previous lessons to unlock it.`
        );
        return;
      }

      try {
        console.log('📍 Navigating to lesson:', lesson.title, '(ID:', lessonId, ')');
        
        // Show loading state
        setContentLoading(true);
        setError(null); // Clear any previous fatal errors
        setNavError(null); // Clear any previous navigation error
        
        // Save current progress before switching
        if (currentLesson && forceSaveProgress) {
          try {
            await forceSaveProgress();
          } catch (saveError) {
            console.warn('⚠️ Failed to save current progress, continuing with navigation:', saveError);
          }
        }
        
        // Flush the single notes pipeline before switching lessons.
        try {
          await flushNotes();
        } catch (saveError) {
          console.warn('⚠️ Failed to save notes before navigation:', saveError);
        }
        
        // Update lesson and module state
        setCurrentLesson(lesson);
        setCurrentModuleId(moduleId);
        setCurrentViewMode('content'); // Reset to content tab when navigating to a new lesson
        
        // Prefetch lesson progress immediately for faster load
        // Progress is loaded by useProgressTracking after the lesson state
        // changes. Do not await a duplicate request here; the old version
        // blocked navigation behind a second network round trip.
        
        // Reset video tracking for new lesson
        setVideoProgress(0);
        setVideoCompleted(false);
        setVideoCurrentTime(0);
        setVideoDuration(0);
        setMixedContentVideoProgress({});
        setMixedContentVideosCompleted(new Set());
        
        // Auto-close sidebar on small screens for better UX
        if (window.innerWidth < 1024) { // lg breakpoint
          setSidebarOpen(false);
          console.log('📱 Auto-closing sidebar on small screen');
        }
        
        // Smooth scroll to top for better user experience
        setTimeout(() => {
          if (contentRef.current) {
            contentRef.current.scrollTo({ top: 0, behavior: 'smooth' });
          }
          window.scrollTo({ top: 0, behavior: 'smooth' });
        }, 100);
        
        // Save to localStorage for session persistence
        saveLastLesson(courseId, lessonId, moduleId);
        
        // Track navigation analytics
        setInteractionHistory(prev => [...prev, {
          type: 'lesson_select',
          lessonId,
          moduleId,
          timestamp: new Date().toISOString(),
          metadata: {
            fromLesson: currentLesson?.id,
            fromModule: currentModuleId,
            navigationMethod: 'direct_select'
          }
        }]);

        console.log('✅ Lesson navigation completed successfully');
        
      } catch (error) {
        console.error('❌ Failed to navigate to lesson:', error);
        setNavError('That lesson could not be opened. You are still on your current lesson — try again in a moment.');
        setContentLoading(false);
      }
    }
  }, [
    currentLesson,
    currentModuleId,
    courseData,
    viewAsStudent,
    lessonCompletionStatus,
    getModuleStatus,
    forceSaveProgress,
    flushNotes,
  ]);

  // Assessment navigation uses the same lesson transition pipeline as the
  // sidebar and lesson controls. This keeps progress/notes flushing and stale
  // content protection in one place.
  const navigateToLessonTab = async (lessonId: number, moduleId: number, tab: ViewMode) => {
    const intentId = ++navigationIntentRef.current;
    if (currentLesson?.id === lessonId) {
      setCurrentViewMode(tab);
      contentRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }

    await handleLessonSelect(lessonId, moduleId);
    if (intentId === navigationIntentRef.current) {
      setCurrentViewMode(tab);
    }
  };

  // `replaceState` keeps the URL shareable, but it does not make the browser
  // Back/Forward buttons restore the in-page lesson and tab by itself.
  useEffect(() => {
    const syncFromHistory = () => {
      const params = new URLSearchParams(window.location.search);
      const lessonId = Number(params.get('lesson') || params.get('lesson_id'));
      const tab = params.get('tab') as ViewMode | null;
      if (tab && ['content', 'notes', 'quiz', 'assignments', 'project'].includes(tab)) {
        setCurrentViewMode(tab);
      }
      if (!lessonId || lessonId === currentLesson?.id) return;
      const target = (courseData?.course?.modules || courseData?.modules || [])
        .map((module: any) => ({ module, lesson: module.lessons?.find((item: any) => item.id === lessonId) }))
        .find((entry: any) => entry.lesson);
      if (target) void handleLessonSelect(lessonId, target.module.id);
    };

    window.addEventListener('popstate', syncFromHistory);
    return () => window.removeEventListener('popstate', syncFromHistory);
    // handleLessonSelect is intentionally read from the render that installed
    // this listener; the listener is replaced whenever course/current lesson changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseData?.course?.modules, courseData?.modules, currentLesson?.id]);

  const handleQuizSelect = (lessonId: number, moduleId: number, quizId: number) => {
    void navigateToLessonTab(lessonId, moduleId, 'quiz');
    setInteractionHistory(prev => [...prev, {
      type: 'quiz_select',
      lessonId,
      moduleId,
      quizId,
      timestamp: new Date().toISOString()
    }]);
  };

  const handleAssignmentSelect = (lessonId: number, moduleId: number, assignmentId: number) => {
    void navigateToLessonTab(lessonId, moduleId, 'assignments');
    setInteractionHistory(prev => [...prev, {
      type: 'assignment_select',
      lessonId,
      moduleId,
      assignmentId,
      timestamp: new Date().toISOString()
    }]);
  };

  const handleProjectSelect = (lessonId: number, moduleId: number, projectId: number) => {
    void navigateToLessonTab(lessonId, moduleId, 'project');
    setInteractionHistory(prev => [...prev, {
      type: 'project_select',
      lessonId,
      moduleId,
      projectId,
      timestamp: new Date().toISOString()
    }]);
  };

  // Handle module unlock
  const handleModuleUnlock = (moduleName: string) => {
    setUnlockedModuleName(moduleName);
    setShowUnlockAnimation(true);
    
    setInteractionHistory(prev => [...prev, {
      type: 'module_unlock',
      moduleName,
      timestamp: new Date().toISOString()
    }]);
  };

  // Handle locked module click - show what's needed to unlock
  const handleLockedModuleClick = useCallback((info: {
    moduleId: number;
    moduleTitle: string;
    moduleIndex: number;
    previousModuleTitle: string;
    previousModuleId: number;
    previousModuleScore: number;
    previousModuleLessonsCompleted: number;
    previousModuleTotalLessons: number;
    requiredScore: number;
  }) => {
    // Don't show locked module modal in instructor preview mode
    if (viewAsStudent) {
      console.log('🔒 Locked module clicked in instructor preview mode - ignoring');
      return;
    }
    
    console.log('🔒 Locked module clicked:', info);
    setLockedModuleInfo(info);
    setShowLockedModuleModal(true);
  }, [viewAsStudent]);

  // When locked module modal opens, fetch enhanced eligibility and score breakdown for previous module
  useEffect(() => {
    const loadEligibility = async () => {
      if (!showLockedModuleModal || !lockedModuleInfo) return;
      try {
        setLockedModuleEligibilityLoading(true);
        setLockedModulePrevScoreBreakdown(null);
        // Fetch eligibility for target module (to unlock)
        const elig = await EnhancedModuleUnlockService.checkModuleUnlockEligibility(lockedModuleInfo.moduleId);
        console.log('✅ Eligibility loaded for module', lockedModuleInfo.moduleId, ':', elig);
        setLockedModuleEligibility(elig);
        // Reconcile the lesson-completion count with the live re-check so the
        // "Action items" card and the "See exactly what's missing" modal can
        // never disagree: a lesson that is marked completed but fails the live
        // re-check (e.g. video < 90%) counts as not completed here too.
        try {
          const failedCount = failedLessonsFromEligibility(elig).length;
          const total = lockedModuleInfo.previousModuleTotalLessons;
          const liveCompleted = Math.max(0, Math.min(total, total - failedCount));
          setLockedModuleInfo((prev) =>
            prev ? { ...prev, previousModuleLessonsCompleted: liveCompleted } : prev
          );
        } catch (_) {
          /* non-fatal */
        }
        // Fetch score breakdown for the previous module (the one that must be passed)
        // This gives us the dynamic weights (e.g. quiz becomes 50% when no final assessment)
        try {
          // First recalculate to ensure stored scores are fresh
          try {
            await ProgressApiService.recalculateModuleScore(lockedModuleInfo.previousModuleId);
          } catch (_) { /* non-fatal */ }
          const prevBreakdown = await ProgressApiService.getModuleScoreBreakdown(lockedModuleInfo.previousModuleId);
          if (prevBreakdown?.breakdown) {
            setLockedModulePrevScoreBreakdown({
              cumulative_score: prevBreakdown.cumulative_score,
              breakdown: prevBreakdown.breakdown,
              assessment_info: prevBreakdown.assessment_info
            });
          }
        } catch (breakdownErr) {
          console.warn('Could not fetch previous module score breakdown:', breakdownErr);
        }
      } catch (e) {
        console.error('❌ Eligibility check failed:', e);
        setLockedModuleEligibility(null);
      } finally {
        setLockedModuleEligibilityLoading(false);
      }
    };
    loadEligibility();
  }, [showLockedModuleModal, lockedModuleInfo]);

  // Auto-unlock next module when current module is completed with passing score
  // `showBlockers` marks explicit user actions (manual unlock button,
  // advancing past the last lesson): when the check bails because lessons
  // are still open, name them instead of failing silently in the console.
  const checkAndUnlockNextModule = useCallback(async (showBlockers = false) => {
    if (unlockingRef.current) return;
    if (!courseData?.course?.modules || !currentModuleId) return;

    // Find current module and next module (needed for blocker messaging too)
    const modules = courseData.course.modules;
    const currentModuleIndex = modules.findIndex((m: any) => m.id === currentModuleId);
    const currentModule = modules[currentModuleIndex];
    const nextModule = modules[currentModuleIndex + 1];

    // Check if all lessons are completed
    const allLessonsCompleted = checkModuleCompletion();
    if (!allLessonsCompleted) {
      console.log('⏭️ Not all lessons completed, skipping module unlock check');
      // Explicit user action: list the lessons that are still open instead
      // of a silent no-op ("lessons not completed" without saying which).
      if (showBlockers) {
        const incompleteLessons = ((currentModule?.lessons || []) as any[]).filter(
          (lesson) => lessonCompletionStatus[lesson.id] !== true
        );
        if (incompleteLessons.length > 0) {
          const missingItems = incompleteLessons.map(
            (lesson) => `Lesson “${lesson.title}” — not completed yet`
          );
          setModuleProgressInfo({
            moduleName: currentModule?.title || 'Current Module',
            nextModuleName: nextModule?.title || 'Next Module',
            currentScore: moduleScoring?.cumulativeScore || 0,
            requiredScore: MODULE_PASSING_THRESHOLD,
            missingItems,
            breakdown: moduleScoring?.breakdown || {
              courseContribution: 0,
              quizzes: 0,
              assignments: 0,
              projects: 0,
              finalAssessment: 0,
            },
            assessmentInfo: undefined,
          });
          setShowModuleProgressModal(true);
        }
      }
      return;
    }
    
    // Get current module score (recalculate first). Use the FRESH state
    // returned by recalculate() — reading moduleScoring here would see the
    // stale values from the last render, so the modal could show a score and
    // breakdown that disagree with each other and with the weights fetch.
    let freshScoring: any = null;
    if (moduleScoring?.recalculate) {
      freshScoring = await moduleScoring.recalculate();
    }
    
    const passingThreshold = MODULE_PASSING_THRESHOLD;
    const currentScore = freshScoring?.cumulativeScore ?? moduleScoring?.cumulativeScore ?? 0;
    const isPassing = currentScore >= passingThreshold;
    
    console.log(`📊 Module ${currentModuleId} score check:`, {
      cumulativeScore: currentScore,
      passingThreshold,
      isPassing
    });
    
    if (!isPassing) {
      console.log(`⚠️ Module score ${currentScore.toFixed(1)}% is below passing threshold ${passingThreshold}%`);
      
      // Try enhanced eligibility for richer guidance. Target the NEXT module
      // (the one we want unlocked) so its previous-module check evaluates the
      // module the student is actually finishing, not the one before it.
      let eligibility: any = null;
      try {
        const targetModuleId = nextModule ? nextModule.id : currentModuleId;
        eligibility = await EnhancedModuleUnlockService.checkModuleUnlockEligibility(targetModuleId);
      } catch (e) {
        // Non-fatal: continue with local breakdown/weights
      }

      // Weights/assessment info: prefer the fresh recalc state (single source
      // with the scores above), then the API, then defaults
      let weights: any = freshScoring?.weights || null;
      let assessmentInfo: any = freshScoring?.assessmentInfo || null;
      
      if (!weights || !assessmentInfo) {
        try {
          const scoreBreakdown = await ProgressApiService.getModuleScoreBreakdown(currentModuleId);
          if (scoreBreakdown?.breakdown && !weights) {
            weights = {
              courseContribution: scoreBreakdown.breakdown.course_contribution?.weight ?? 10,
              quizzes: scoreBreakdown.breakdown.quizzes?.weight ?? 0,
              assignments: scoreBreakdown.breakdown.assignments?.weight ?? 0,
              projects: scoreBreakdown.breakdown.projects?.weight ?? 0,
              finalAssessment: scoreBreakdown.breakdown.final_assessment?.weight ?? 0
            };
          }
          if (scoreBreakdown?.assessment_info && !assessmentInfo) {
            assessmentInfo = {
              hasQuizzes: scoreBreakdown.assessment_info.has_quizzes,
              hasAssignments: scoreBreakdown.assessment_info.has_assignments,
              hasProjects: scoreBreakdown.assessment_info.has_projects,
              hasFinalAssessment: scoreBreakdown.assessment_info.has_final_assessment,
              isReadingOnly: scoreBreakdown.assessment_info.is_reading_only
            };
          }
        } catch (err) {
          console.warn('Could not fetch dynamic weights, using defaults');
        }
      }
      
      if (!weights) {
        weights = { courseContribution: 10, quizzes: 30, assignments: 40, projects: 0, finalAssessment: 20 };
      }
      if (!assessmentInfo) {
        assessmentInfo = { hasQuizzes: true, hasAssignments: true, hasProjects: false, hasFinalAssessment: true, isReadingOnly: false };
      }
      
      // Show what's missing to reach the passing score
      const missingItems: string[] = [];
      const breakdown = freshScoring?.breakdown || moduleScoring?.breakdown || {
        courseContribution: 0,
        quizzes: 0,
        assignments: 0,
        projects: 0,
        finalAssessment: 0
      };
      
      // Prefer backend guidance when available: named failed lessons first,
      // then recommendations (the helper strips duplicate `Lesson '…'` lines).
      const eligibilityItems = mergeMissingItems(eligibility);
      if (eligibilityItems.length) {
        missingItems.push(...eligibilityItems);
      } else {
        // Check each component and suggest improvements (only for available components)
        if (weights.courseContribution > 0 && breakdown.courseContribution < MODULE_PASSING_THRESHOLD) {
          missingItems.push(`Reading & Engagement: ${breakdown.courseContribution.toFixed(0)}% (aim for ${MODULE_PASSING_THRESHOLD}%+)`);
        }
        if (weights.quizzes > 0 && breakdown.quizzes < MODULE_PASSING_THRESHOLD) {
          missingItems.push(`Quiz Score: ${breakdown.quizzes.toFixed(0)}% (aim for ${MODULE_PASSING_THRESHOLD}%+)`);
        }
        if (weights.assignments > 0 && breakdown.assignments < MODULE_PASSING_THRESHOLD) {
          missingItems.push(`Assignment Score: ${breakdown.assignments.toFixed(0)}% (aim for ${MODULE_PASSING_THRESHOLD}%+)`);
        }
        if ((weights.projects || 0) > 0 && (breakdown.projects || 0) < MODULE_PASSING_THRESHOLD) {
          missingItems.push(`Project Score: ${(breakdown.projects || 0).toFixed(0)}% (aim for ${MODULE_PASSING_THRESHOLD}%+)`);
        }
        if (weights.finalAssessment > 0 && breakdown.finalAssessment < MODULE_PASSING_THRESHOLD) {
          missingItems.push(`Final Assessment: ${breakdown.finalAssessment.toFixed(0)}% (aim for ${MODULE_PASSING_THRESHOLD}%+)`);
        }
      }
      
      // Show the modal with missing requirements
      if (nextModule) {
        setModuleProgressInfo({
          moduleName: currentModule?.title || 'Current Module',
          nextModuleName: nextModule?.title || 'Next Module',
          currentScore,
          requiredScore: passingThreshold,
          missingItems,
          breakdown,
          weights,
          assessmentInfo
        });
        setShowModuleProgressModal(true);
      }
      
      return;
    }
    
    // Check if there's a next module to unlock
    if (!nextModule) {
      console.log('📚 Last module in course - checking for course completion');
      await checkCourseCompletion();
      return;
    }
    
    // Prefer enhanced unlock flow
    unlockingRef.current = true;
    try {
      // Pass the next module ID (the one to unlock), not the current module ID
      const unlock = await EnhancedModuleUnlockService.attemptModuleUnlock(nextModule.id);
      // Refresh progress after attempt
      await progressiveLearning.refreshProgress();

      if (unlock?.success) {
        if (unlock?.course_completed) {
          console.log('🎉 Course completion detected via enhanced unlock!');
          await checkCourseCompletion();
          return;
        }
        if (unlock?.next_module?.title || nextModule?.title) {
          handleModuleUnlock((unlock?.next_module?.title) || (nextModule?.title || 'Next Module'));
          console.log(`✅ Successfully unlocked module: ${(unlock?.next_module?.title) || nextModule?.title}`);
        }
        return;
      }

      // If enhanced unlock failed, surface eligibility guidance
      try {
        const eligibility = await EnhancedModuleUnlockService.checkModuleUnlockEligibility(nextModule.id);
        const fallbackMissing = mergeMissingItems(eligibility);
        const breakdown = freshScoring?.breakdown || moduleScoring?.breakdown || { courseContribution: 0, quizzes: 0, assignments: 0, projects: 0, finalAssessment: 0 };

        // Fetch dynamic weights so the modal reflects correct percentages
        // (quiz becomes 50% when no final assessment is available)
        let fallbackWeights = { courseContribution: 10, quizzes: 30, assignments: 40, projects: 0, finalAssessment: 20 };
        let fallbackAssessmentInfo: { hasQuizzes: boolean; hasAssignments: boolean; hasProjects?: boolean; hasFinalAssessment: boolean; isReadingOnly: boolean } | undefined;
        try {
          const scoreBreakdown = await ProgressApiService.getModuleScoreBreakdown(currentModuleId);
          if (scoreBreakdown?.breakdown) {
            fallbackWeights = {
              courseContribution: scoreBreakdown.breakdown.course_contribution?.weight || 10,
              quizzes: scoreBreakdown.breakdown.quizzes?.weight || 30,
              assignments: scoreBreakdown.breakdown.assignments?.weight || 40,
              projects: scoreBreakdown.breakdown.projects?.weight || 0,
              finalAssessment: scoreBreakdown.breakdown.final_assessment?.weight || 0
            };
          }
          if (scoreBreakdown?.assessment_info) {
            fallbackAssessmentInfo = {
              hasQuizzes: scoreBreakdown.assessment_info.has_quizzes,
              hasAssignments: scoreBreakdown.assessment_info.has_assignments,
              hasProjects: scoreBreakdown.assessment_info.has_projects,
              hasFinalAssessment: scoreBreakdown.assessment_info.has_final_assessment,
              isReadingOnly: scoreBreakdown.assessment_info.is_reading_only
            };
          }
        } catch (_weightErr) {
          // Non-fatal: keep default weights
        }

        setModuleProgressInfo({
          moduleName: currentModule?.title || 'Current Module',
          nextModuleName: nextModule?.title || 'Next Module',
          currentScore,
          requiredScore: passingThreshold,
          missingItems: fallbackMissing,
          breakdown,
          weights: fallbackWeights,
          assessmentInfo: fallbackAssessmentInfo
        });
        setShowModuleProgressModal(true);
      } catch (_) {
        // As last resort, fall back to legacy completion to remain compatible
        try {
          const legacy = await AssessmentApiService.submitModuleCompletion(currentModuleId);
          await progressiveLearning.refreshProgress();
          if (!nextModule) {
            await checkCourseCompletion();
          } else if (legacy?.passed && legacy?.can_proceed && nextModule?.title) {
            handleModuleUnlock(nextModule.title);
          }
        } catch (legacyErr) {
          console.warn('Legacy completion also failed:', legacyErr);
        }
      }
    } finally {
      unlockingRef.current = false;
    }
  }, [courseData?.course?.modules, currentModuleId, checkModuleCompletion, moduleScoring, progressiveLearning, checkCourseCompletion, handleModuleUnlock]);

  // Update ref when checkAndUnlockNextModule changes
  useEffect(() => {
    checkAndUnlockNextModuleRef.current = checkAndUnlockNextModule;
  }, [checkAndUnlockNextModule]);

  // Load lesson-specific bookmark state from the backend whenever the lesson
  // changes. Course-level bookmarks are a separate legacy resource.
  useEffect(() => {
    const lessonId = currentLesson?.id;
    const requestId = ++bookmarkRequestRef.current;
    if (!lessonId || !isAuthenticated) {
      setIsBookmarked(false);
      return;
    }

    StudentApiService.getLessonBookmarks(lessonId)
      .then((bookmarks) => {
        if (requestId === bookmarkRequestRef.current && activeLessonIdRef.current === lessonId) {
          setIsBookmarked(bookmarks.some((bookmark: any) => bookmark.lesson_id === lessonId));
        }
      })
      .catch((error) => {
        if (requestId === bookmarkRequestRef.current) {
          console.warn('Failed to load lesson bookmark state:', error);
          setIsBookmarked(false);
        }
      });
  }, [currentLesson?.id, isAuthenticated]);

  // Persist the bookmark before reflecting it in the UI. This keeps the
  // control aligned with the backend if a request fails.
  const handleBookmark = useCallback(async () => {
    const lessonId = activeLessonIdRef.current;
    if (!lessonId) return;
    const nextValue = !isBookmarked;
    const requestId = ++bookmarkRequestRef.current;

    try {
      if (nextValue) {
        await StudentApiService.addLessonBookmark(lessonId);
      } else {
        await StudentApiService.removeLessonBookmark(lessonId);
      }
      if (requestId !== bookmarkRequestRef.current || activeLessonIdRef.current !== lessonId) return;
      setIsBookmarked(nextValue);
      setInteractionHistory(prev => [...prev, {
        type: 'bookmark_toggle',
        lessonId,
        bookmarked: nextValue,
        timestamp: new Date().toISOString()
      }]);
    } catch (error) {
      console.warn('Failed to update lesson bookmark:', error);
      // The control deliberately does NOT flip on failure, so say why —
      // otherwise the click looks like it did nothing.
      toast.error('Could not save your bookmark. Please try again.');
    }
  }, [isBookmarked]);

  // Handle share
  const handleShare = async () => {
    setInteractionHistory(prev => [...prev, {
      type: 'share_lesson',
      lessonId: currentLesson?.id,
      timestamp: new Date().toISOString()
    }]);

    try {
      if (navigator.share && currentLesson) {
        await navigator.share({
          title: currentLesson.title,
          text: `Check out this lesson: ${currentLesson.title}`,
          url: window.location.href
        });
      } else if (navigator.clipboard) {
        await navigator.clipboard.writeText(window.location.href);
        toast.success('Lesson link copied to clipboard');
      } else {
        toast.error('Sharing is not supported in this browser.');
      }
    } catch (error: any) {
      // AbortError = the learner dismissed the share sheet; that's not a failure.
      if (error?.name === 'AbortError') return;
      console.warn('Lesson share was not completed:', error);
      toast.error('Could not share this lesson. Your progress was not affected.');
    }
  };

  // Track interactions
  const trackInteraction = useCallback((type: string, data?: any) => {
    setInteractionHistory(prev => [...prev.slice(-199), {
      type,
      lessonId: currentLesson?.id,
      timestamp: new Date().toISOString(),
      ...data
    }]);
    
    // Handle quiz completion
    if (type === 'quiz_completed' && data?.quizId) {
      console.log(`📝 Quiz completed: quizId=${data.quizId}, score=${data.score}, passed=${data.passed}`);
      
      // ===== FIX: Update current lesson quiz score immediately =====
      if (typeof data.score === 'number') {
        setCurrentLessonQuizScore(data.score);
        console.log(`📊 Updated currentLessonQuizScore to: ${data.score}%`);
      }
      // ===== END FIX =====
      
      setQuizCompletionStatus(prev => ({
        ...prev,
        [data.quizId]: {
          completed: true,
          score: data.score || 0,
          passed: data.passed || false
        }
      }));
      
      // A quiz attempt is not lesson completion. The backend remains the
      // authority for completion because reading, engagement, quiz and
      // assignment requirements may all still be outstanding.
      
      // Refresh module scoring to show updated score
      if (moduleScoring?.recalculate) {
        setTimeout(() => {
          moduleScoring.recalculate();
          
          // Check if module can be unlocked after quiz completion
          // Wait for score recalculation to complete
          setTimeout(() => {
            if (checkAndUnlockNextModuleRef.current) {
              checkAndUnlockNextModuleRef.current();
            }
          }, 1000);
        }, 500);
      }
      
      // Update course completion stats
      checkCourseCompletion();
    }
  }, [currentLesson?.id, moduleScoring, checkCourseCompletion]);

  // Navigation helpers
  const courseModules = useMemo(
    () => courseData?.course?.modules || courseData?.modules || [],
    [courseData]
  );
  const allLessons = useMemo(() => NavUtils.getAllLessons(courseModules), [courseModules]);
  const currentLessonIndex = useMemo(
    () => NavUtils.getCurrentLessonIndex(currentLesson, courseModules),
    [currentLesson, courseModules]
  );

  const hasPrevLesson = NavUtils.hasPrevLesson(
    currentLessonIndex,
    allLessons,
    getModuleStatus,
    lessonCompletionStatus
  );

  // Check if current lesson is the last lesson in the current module
  const isLastLessonInModule = useMemo(() => {
    if (!courseData?.course?.modules || !currentModuleId || !currentLesson) return false;
    
    const currentModule = courseData.course.modules.find((m: any) => m.id === currentModuleId);
    if (!currentModule?.lessons || currentModule.lessons.length === 0) return false;
    
    const moduleLessons = currentModule.lessons;
    const lessonIndex = moduleLessons.findIndex((l: any) => l.id === currentLesson.id);
    
    const isLast = lessonIndex === moduleLessons.length - 1;
    
    // Debug logging
    if (isLast) {
      console.log('📍 Last lesson detected:', {
        currentLessonId: currentLesson.id,
        currentLessonTitle: currentLesson.title,
        moduleId: currentModuleId,
        lessonIndex,
        totalLessons: moduleLessons.length
      });
    }
    
    return isLast;
  }, [courseData?.course?.modules, currentModuleId, currentLesson]);

  // Get next module info
  const nextModuleInfo = useMemo(() => {
    if (!courseData?.course?.modules || !currentModuleId) return null;
    
    const modules = courseData.course.modules;
    const currentModuleIndex = modules.findIndex((m: any) => m.id === currentModuleId);
    
    if (currentModuleIndex < 0 || currentModuleIndex >= modules.length - 1) return null;
    
    const nextModule = modules[currentModuleIndex + 1];
    
    // Debug logging
    if (nextModule) {
      console.log('📍 Next module info:', {
        currentModuleIndex,
        totalModules: modules.length,
        nextModuleId: nextModule.id,
        nextModuleTitle: nextModule.title
      });
    }
    
    return nextModule ? { id: nextModule.id, title: nextModule.title } : null;
  }, [courseData?.course?.modules, currentModuleId]);

  // Check if current module is the last module in the course
  const isLastModule = useMemo(() => {
    if (!courseData?.course?.modules || !currentModuleId) return false;
    
    const modules = courseData.course.modules;
    const currentModuleIndex = modules.findIndex((m: any) => m.id === currentModuleId);
    
    const isLast = currentModuleIndex === modules.length - 1;
    
    // Debug logging
    if (isLast) {
      console.log('📍 Last module detected:', {
        currentModuleId,
        currentModuleIndex,
        totalModules: modules.length
      });
    }
    
    return isLast;
  }, [courseData?.course?.modules, currentModuleId]);

  // Check if user can unlock next module (lesson completion + backend module score)
  const canUnlockNextModule = useMemo(() => {
    if (!isLastLessonInModule || !nextModuleInfo) return false;
    const score = moduleScoring?.cumulativeScore ?? 0;
    return isLessonCompleted && score >= MODULE_PASSING_THRESHOLD;
  }, [isLastLessonInModule, nextModuleInfo, moduleScoring?.cumulativeScore, isLessonCompleted]);

  // Calculate hasNextLesson after canUnlockNextModule is defined
  const hasNextLesson = NavUtils.hasNextLesson(
    currentLessonIndex,
    allLessons,
    currentModuleId,
    getModuleStatus,
    lessonCompletionStatus,
    isLessonCompleted,
    canUnlockNextModule
  );

  // Navigation function - defined after canUnlockNextModule
  // This wrapper handles unlock logic before navigation
  const navigateToLesson = async (direction: 'prev' | 'next') => {
    // If navigating next and we can unlock the next module, trigger unlock first
    if (direction === 'next' && canUnlockNextModule && isLastLessonInModule && nextModuleInfo) {
      console.log('🔓 Auto-triggering module unlock before navigation');
      try {
        // Call the unlock API
        const result = await AssessmentApiService.submitModuleCompletion(currentModuleId!);
        if (result.passed && result.can_proceed) {
          console.log('✅ Module unlocked successfully');
          // Refresh progress to update module statuses
          await progressiveLearning.refreshProgress();
        }
      } catch (error) {
        console.warn('Module unlock failed, attempting navigation anyway:', error);
      }
    }
    
    NavUtils.navigateToLesson(
      direction,
      currentLesson,
      courseModules,
      currentModuleId,
      getModuleStatus,
      handleLessonSelect,
      lessonCompletionStatus,
      isLessonCompleted,
      canUnlockNextModule
    );
    
    // Scroll after navigation (handleLessonSelect already handles this)
  };

  // Keyboard navigation: Alt+ArrowLeft / ArrowRight move between lessons.
  // Skipped while typing (inputs, textareas, contenteditable) so quiz answers
  // and notes are never stolen. Wrapped in a ref so the listener is not
  // re-registered on every render.
  const navigateToLessonRef = useRef(navigateToLesson);
  navigateToLessonRef.current = navigateToLesson;
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!event.altKey || (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return;
      }
      event.preventDefault();
      void navigateToLessonRef.current(event.key === 'ArrowLeft' ? 'prev' : 'next');
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, []);

  // State for unlock button loading
  const [isUnlockingModule, setIsUnlockingModule] = useState(false);

  // Handle unlock next module button click
  const handleUnlockNextModuleClick = useCallback(async () => {
    if (!currentModuleId || !nextModuleInfo) return;
    
    setIsUnlockingModule(true);
    try {
      console.log(`🔓 Manual unlock triggered for next module: ${nextModuleInfo.title}`);
      
      // IMPORTANT: Force save the current lesson progress first
      // This ensures the last lesson's score is saved to the database
      console.log('💾 Saving current lesson progress before module unlock...');
      try {
        await forceSaveProgress();
        console.log('✅ Lesson progress saved successfully');
      } catch (saveError) {
        console.warn('⚠️ Could not save lesson progress:', saveError);
        // Continue with unlock anyway - the progress might already be saved
      }
      
      // Recalculate module score to ensure it reflects latest progress
      if (moduleScoring?.recalculate) {
        await moduleScoring.recalculate();
      }
      
      // Call the existing checkAndUnlockNextModule function. This is an
      // explicit user action, so blockers must be listed if it bails.
      if (checkAndUnlockNextModuleRef.current) {
        await checkAndUnlockNextModuleRef.current(true);
      }
      
      // Refresh progress to get updated module statuses
      await progressiveLearning.refreshProgress();
      
    } catch (error) {
      console.error('Failed to unlock next module:', error);
    } finally {
      setIsUnlockingModule(false);
    }
  }, [currentModuleId, nextModuleInfo, progressiveLearning, forceSaveProgress, moduleScoring]);

  // Authentication loading state - show while auth is being initialized
  if (authLoading) {
    return (
      <div className="min-h-screen bg-[#0a0e1a] flex items-center justify-center">
        <Card className="w-full max-w-sm mx-4 bg-gray-800/50 border-gray-700">
          <CardContent className="p-8 text-center">
            <Loader2 className="h-8 w-8 animate-spin mx-auto mb-4 text-green-400" />
            <h3 className="text-lg font-semibold mb-2 text-white">Verifying Your Access</h3>
            <p className="text-gray-300">Checking your authentication status...</p>
          </CardContent>
        </Card>
      </div>
    );
  }

  // Not authenticated - show redirecting state (useEffect will handle redirect)
  if (!isAuthenticated) {
    return (
      <div className="min-h-screen bg-[#0a0e1a] flex items-center justify-center">
        <Card className="w-full max-w-sm mx-4 bg-gray-800/50 border-gray-700">
          <CardContent className="p-8 text-center">
            <Loader2 className="h-8 w-8 animate-spin mx-auto mb-4 text-orange-400" />
            <h3 className="text-lg font-semibold mb-2 text-white">Access Required</h3>
            <p className="text-gray-300">Redirecting to login...</p>
          </CardContent>
        </Card>
      </div>
    );
  }

  // Loading state
  if (loading) {
    return (
      <div className="min-h-screen bg-[#0a0e1a] flex items-center justify-center">
        <Card className="w-full max-w-sm mx-4 bg-gray-800/50 border-gray-700">
          <CardContent className="p-8 text-center">
            <Loader2 className="h-8 w-8 animate-spin mx-auto mb-4 text-blue-400" />
            <h3 className="text-lg font-semibold mb-2 text-white">Loading Learning Interface</h3>
            <p className="text-gray-300">Preparing your enhanced learning experience...</p>
          </CardContent>
        </Card>
      </div>
    );
  }

  // Enhanced error state with specific messages and retry functionality
  if (error) {
    // Determine error type and customize message
    const isNotPublished = error.toLowerCase().includes('not available') || error.toLowerCase().includes('not published');
    const isNotEnrolled = error.toLowerCase().includes('not enrolled');
    const isNotFound = error.toLowerCase().includes('not found');
    const isNetworkError = error.toLowerCase().includes('network') || error.toLowerCase().includes('fetch') || error.toLowerCase().includes('timeout');
    
    let errorIcon = <AlertCircle className="h-12 w-12 text-red-400 mx-auto mb-4" />;
    let errorTitle = "Unable to Load Course";
    let errorMessage = error;
    let errorDescription = "";
    let borderColor = "border-red-900/50";
    let titleColor = "text-red-300";
    let messageColor = "text-red-200";
    let showRetry = false;
    
    if (isCohortNotStarted) {
      errorIcon = <CalendarDays className="h-12 w-12 text-indigo-400 mx-auto mb-4" />;
      errorTitle = "Cohort Has Not Started Yet";
      errorMessage = paymentInfo?.message || "Your cohort has not started yet.";
      errorDescription = "Your enrollment is confirmed and payment is verified. The learning content will become available once the cohort officially begins.";
      borderColor = "border-indigo-900/50";
      titleColor = "text-indigo-300";
      messageColor = "text-indigo-200";
    } else if (isPaymentRequired) {
      const pi = paymentInfo;

      // ── Payment Submitted, Pending Admin Approval ──
      if (isPaymentPending) {
        errorIcon = <Clock className="h-12 w-12 text-blue-400 mx-auto mb-4" />;
        errorTitle = "Payment Submitted — Pending Approval";
        errorMessage = "Your payment has been submitted and is awaiting verification by an administrator.";
        errorDescription = "This usually takes 1-2 business days. You'll receive an email once your payment is verified. If you have questions, please contact support.";
        borderColor = "border-blue-900/50";
        titleColor = "text-blue-300";
        messageColor = "text-blue-200";
      } else {
        // ── No Payment Yet — Show Payment Card ──
        errorIcon = <CreditCard className="h-12 w-12 text-amber-400 mx-auto mb-4" />;

        const isScholarship = pi?.cohort_enrollment_type === 'scholarship' && pi?.cohort_scholarship_type === 'partial';
        errorTitle = isScholarship ? "Partial Scholarship — Payment Required" : "Tuition Payment Required";

        if (pi?.cohort_effective_price != null && pi.cohort_effective_price > 0) {
          const cur = pi.cohort_currency || 'USD';
          const price = Number(pi.cohort_effective_price).toLocaleString();
          errorMessage = `Amount due: ${cur} ${price}`;
          if (pi.cohort_scholarship_percentage) {
            errorMessage += ` (${pi.cohort_scholarship_percentage}% scholarship applied)`;
          }
        } else {
          errorMessage = "Your enrollment requires payment before you can access this course.";
        }

        if (pi?.cohort_installment_enabled && pi?.cohort_installment_count && pi.cohort_installment_count > 1) {
          const dueNow = pi.cohort_amount_due != null ? ` — ${pi.cohort_currency || 'USD'} ${Number(pi.cohort_amount_due).toLocaleString()} due now` : '';
          errorDescription = `Installment plan available: ${pi.cohort_installment_count} payments${dueNow}. `;
        }
        errorDescription += "Please complete your payment to unlock the course content.";

        borderColor = "border-amber-900/50";
        titleColor = "text-amber-300";
        messageColor = "text-amber-200";
      }
    } else if (isNetworkError) {
      errorIcon = <Wifi className="h-12 w-12 text-orange-400 mx-auto mb-4" />;
      errorTitle = "Connection Issue";
      errorMessage = "Unable to connect to the learning platform.";
      errorDescription = "Please check your internet connection and try again. If the problem persists, contact support.";
      borderColor = "border-orange-900/50";
      titleColor = "text-orange-300";
      messageColor = "text-orange-200";
      showRetry = true;
    } else if (isNotPublished) {
      errorIcon = <Lock className="h-12 w-12 text-yellow-400 mx-auto mb-4" />;
      errorTitle = "Course Not Yet Available";
      errorMessage = "This course has not been published yet.";
      errorDescription = "The instructor is still preparing this course content. Please check back later or contact your instructor for more information.";
      borderColor = "border-yellow-900/50";
      titleColor = "text-yellow-300";
      messageColor = "text-yellow-200";
    } else if (isNotEnrolled) {
      errorIcon = <Lock className="h-12 w-12 text-orange-400 mx-auto mb-4" />;
      errorTitle = "Enrollment Required";
      errorMessage = "You are not enrolled in this course.";
      errorDescription = "To access this course content, you need to enroll first. Visit the course page to enroll.";
      borderColor = "border-orange-900/50";
      titleColor = "text-orange-300";
      messageColor = "text-orange-200";
    } else if (isNotFound) {
      errorIcon = <BookOpen className="h-12 w-12 text-gray-400 mx-auto mb-4" />;
      errorTitle = "Course Not Found";
      errorMessage = "The requested course could not be found.";
      errorDescription = "This course may have been removed or the link is incorrect. Please check the URL or return to your dashboard.";
      borderColor = "border-gray-700";
      titleColor = "text-gray-300";
      messageColor = "text-gray-400";
    } else {
      showRetry = true; // Show retry for generic errors
    }
    
    const handleRetry = () => {
      setError(null);
      setLoading(true);
      window.location.reload();
    };

    return (
      <div className="min-h-screen bg-[#0a0e1a] flex items-center justify-center p-4">
        <Card className={`w-full max-w-md bg-gray-800/50 ${borderColor}`}>
          <CardContent className="p-8 text-center">
            {errorIcon}
            <h3 className={`text-xl font-semibold mb-2 ${titleColor}`}>{errorTitle}</h3>
            <p className={`${messageColor} mb-2 font-medium`}>{errorMessage}</p>
            {errorDescription && (
              <p className="text-gray-400 text-sm mb-6">{errorDescription}</p>
            )}
            {isCohortNotStarted && paymentInfo?.cohort_start && (
              <div className="mb-6 p-4 bg-indigo-900/20 rounded-lg border border-indigo-500/20">
                <p className="text-indigo-400 text-xs font-medium uppercase tracking-wider mb-3">Time Until Cohort Starts</p>
                <div className="flex justify-center">
                  <CohortCountdownTimer startDate={paymentInfo.cohort_start} size="md" />
                </div>
              </div>
            )}
            <div className="flex flex-col sm:flex-row gap-3 justify-center">
              {isPaymentRequired ? (
                isPaymentPending ? (
                  <>
                    <Button asChild className="bg-blue-600 hover:bg-blue-700 text-white font-semibold">
                      <Link href="/student/mylearning">My Learning</Link>
                    </Button>
                    <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                      <Link href="/student/dashboard">Dashboard</Link>
                    </Button>
                    <p className="text-xs text-gray-500 mt-2">
                      Questions? <Link href="/contact" className="text-blue-400 hover:underline">Contact Support</Link>
                    </p>
                  </>
                ) : (
                  <>
                    <Button onClick={() => setPaymentModalOpen(true)} className="bg-amber-500 hover:bg-amber-600 text-white font-semibold">
                      <CreditCard className="h-4 w-4 mr-2" />
                      Pay Now
                    </Button>
                    <Button asChild variant="outline" className="border-amber-600 text-amber-300 hover:bg-amber-900/30">
                      <Link href="/student/mylearning">My Learning</Link>
                    </Button>
                    <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                      <Link href="/student/dashboard">Dashboard</Link>
                    </Button>
                  </>
                )
              ) : isNotEnrolled ? (
                <>
                  <Button asChild className="bg-green-600 hover:bg-green-700">
                    <Link href={`/courses/${courseId}`}>Enroll Now</Link>
                  </Button>
                  <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                    <Link href="/student/dashboard">Back to Dashboard</Link>
                  </Button>
                </>
              ) : isNotPublished ? (
                <>
                  <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                    <Link href="/student/dashboard">Back to Dashboard</Link>
                  </Button>
                </>
              ) : (
                <>
                  {showRetry && (
                    <Button onClick={handleRetry} className="bg-blue-600 hover:bg-blue-700">
                      <RefreshCw className="h-4 w-4 mr-2" />
                      Try Again
                    </Button>
                  )}
                  <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                    <Link href={`/courses/${courseId}`}>View Course</Link>
                  </Button>
                  <Button asChild variant="outline" className="border-gray-600 text-gray-300 hover:bg-gray-700">
                    <Link href="/student/dashboard">Dashboard</Link>
                  </Button>
                </>
              )}
            </div>
          </CardContent>
        </Card>

        {/* Payment Modal for Payment Required Access (only show when not pending payment) */}
        {isPaymentRequired && !isPaymentPending && (() => {
          // Get effective enabled payment methods from course settings (same logic as application form)
          const effectivePaymentMethods: string[] =
            (paymentInfo?.cohort_payment_methods && paymentInfo.cohort_payment_methods.length > 0)
              ? paymentInfo.cohort_payment_methods
              : (courseData?.course?.payment_methods && courseData.course.payment_methods.length > 0)
                ? courseData.course.payment_methods
                : []; // No hardcoded default — show the modal's "not configured" state instead of an unenabled method
          
          return (
            <PaymentModal
              open={paymentModalOpen}
              onOpenChange={setPaymentModalOpen}
              courseId={courseId}
              courseName={paymentInfo?.course_title || courseData?.course?.title || 'Course'}
              amount={paymentInfo?.cohort_effective_price || 0}
              currency={paymentInfo?.cohort_currency || 'USD'}
              enrollmentId={paymentInfo?.enrollment_id || 0}
              cohortId={paymentInfo?.cohort_id}
              isPartialScholarship={paymentInfo?.cohort_enrollment_type === 'scholarship' && paymentInfo?.cohort_scholarship_type === 'partial'}
              scholarshipPercentage={paymentInfo?.cohort_scholarship_percentage || 0}
              paymentMethods={effectivePaymentMethods}
              onPaymentSuccess={() => {
                setPaymentModalOpen(false);
                // Reload page to refresh access
                window.location.reload();
              }}
            />
          );
        })()}
      </div>
    );
  }

  // Course not found
  if (!courseData || (!courseData.course && !courseData.id && !courseData.title)) {
    return (
      <div className="min-h-screen bg-[#0a0e1a] flex items-center justify-center p-4">
        <Card className="w-full max-w-md bg-gray-800/50 border-gray-700">
          <CardContent className="p-8 text-center">
            <BookOpen className="h-12 w-12 text-yellow-400 mx-auto mb-4" />
            <h3 className="text-lg font-semibold mb-2 text-white">Course Not Found</h3>
            <p className="text-gray-300 mb-4">The requested course could not be found.</p>
            <Button asChild className="bg-blue-600 hover:bg-blue-700">
              <Link href="/student/dashboard">Return to Dashboard</Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  const course = courseData.course || courseData;

  return (
    <div className="min-h-screen bg-[#0a0e1a]">
      {/* Instructor Preview Mode Indicator */}
      {viewAsStudent && (
        <div className="relative z-50 bg-yellow-500/95 text-black px-4 py-2 text-center text-sm font-medium">
          Instructor preview mode — all modules are unlocked for preview
        </div>
      )}
      <LearningHeader
        courseTitle={course.title || ''}
        currentLessonTitle={currentLesson?.title}
        sidebarOpen={sidebarOpen}
        setSidebarOpen={setSidebarOpen}
        timeSpent={timeSpent}
        engagementScore={engagementScore}
        currentLessonIndex={currentLessonIndex}
        totalLessons={allLessons.length}
        isBookmarked={isBookmarked}
        focusMode={focusMode}
        courseId={courseId}
        onBookmark={handleBookmark}
        onShare={handleShare}
        onToggleFocus={() => {
          setFocusMode((enabled) => {
            if (!enabled) setSidebarOpen(false);
            return !enabled;
          });
        }}
        helpDialogOpen={helpDialogOpen}
        setHelpDialogOpen={setHelpDialogOpen}
      />

      {/* Recoverable navigation / action error — never replaces the player. */}
      {navError && (
        <div
          role="alert"
          className="relative z-40 mx-3 mt-3 flex items-start gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <p className="flex-1 leading-relaxed">{navError}</p>
          <button
            type="button"
            onClick={() => setNavError(null)}
            className="shrink-0 rounded p-1 text-amber-300 hover:bg-amber-500/20 hover:text-amber-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
            aria-label="Dismiss message"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      )}

      <div className={focusMode ? 'block' : 'flex'}>
        {!focusMode && <LearningSidebar
          sidebarOpen={sidebarOpen}
          setSidebarOpen={setSidebarOpen}
          modules={courseModules}
          currentLessonId={currentLesson?.id}
          currentModuleId={currentModuleId}
          getModuleStatus={getModuleStatus}
          onLessonSelect={handleLessonSelect}
          onQuizSelect={handleQuizSelect}
          onAssignmentSelect={handleAssignmentSelect}
          onProjectSelect={handleProjectSelect}
          lessonAssessments={lessonAssessments}
          lessonCompletionStatus={lessonCompletionStatus}
          quizCompletionStatus={quizCompletionStatus}
          onLockedModuleClick={handleLockedModuleClick}
          viewAsStudent={viewAsStudent}
          totalModuleCount={courseData?.course?.total_module_count}
          releasedModuleCount={courseData?.course?.released_module_count}
          progressRefreshTrigger={sidebarProgressTrigger}
        />}

        {currentLesson ? (
          <LessonContent
            currentLesson={currentLesson}
            lessonQuiz={lessonQuiz}
            lessonAssignments={lessonAssignments}
            lessonProjectId={lessonProjectId}
            contentLoading={contentLoading}
            quizLoadError={quizLoadError}
            contentLoadError={assignmentLoadError}
            readingProgress={readingProgress}
            engagementScore={engagementScore}
            timeSpent={timeSpent}
            scrollProgress={scrollProgress}
            isLessonCompleted={isLessonCompleted}
            currentViewMode={currentViewMode}
            setCurrentViewMode={setCurrentViewMode}
            lessonNotes={lessonNotes}
            setLessonNotes={setLessonNotes}
            notesSaveStatus={notesSaveStatus}
            contentRef={contentRef}
            onVideoProgress={handleVideoProgress}
            onVideoComplete={handleVideoComplete}
            onMixedContentVideoProgress={handleMixedContentVideoProgress}
            onMixedContentVideoComplete={handleMixedContentVideoComplete}
            videoProgress={videoProgress}
            videoCurrentTime={videoCurrentTime}
            videoDuration={videoDuration}
            savedVideoProgress={progressLoaded ? savedVideoProgress : 0}
            savedVideoCurrentTime={progressLoaded ? savedVideoCurrentTime : 0}
            savedVideoCompleted={progressLoaded ? savedVideoCompleted : false}
            mixedContentVideoProgress={mixedContentVideoProgress}
            hasUnwatchedVideo={hasUnwatchedVideo}
            moduleScoring={moduleScoring}
            lessonScore={lessonScore}
            currentLessonQuizScore={currentLessonQuizScore}
            currentLessonAssignmentScore={currentLessonAssignmentScore}
            currentModuleId={currentModuleId}
            currentLessonIndex={currentLessonIndex}
            totalLessons={allLessons.length}
            hasNextLesson={hasNextLesson}
            hasPrevLesson={hasPrevLesson}
            onNavigate={navigateToLesson}
            onTrackInteraction={trackInteraction}
            onReloadContent={reloadLessonContent}
            onQuizComplete={handleQuizComplete}
            onAssignmentSubmit={handleAssignmentSubmit}
            getModuleStatus={getModuleStatus}
            allLessons={allLessons}
            isLastLessonInModule={isLastLessonInModule}
            isLastModule={isLastModule}
            nextModuleInfo={nextModuleInfo}
            onUnlockNextModule={handleUnlockNextModuleClick}
            isUnlockingModule={isUnlockingModule}
            courseId={courseId}
            onManualComplete={handleManualCompletion}
            canManuallyComplete={canManuallyComplete()}
            focusMode={focusMode}
            onSectionProgress={handleSectionProgress}
          />
        ) : (
          <div className="flex-1 min-w-0">
            <div className="h-[calc(100vh-4rem)] flex items-center justify-center">
              <div className="bg-gray-800/50 rounded-lg shadow-sm border border-gray-700 p-8 text-center max-w-md">
                <BookOpen className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                <h3 className="text-lg font-semibold mb-2 text-white">No Lesson Selected</h3>
                <p className="text-gray-300">Select a lesson from the sidebar to begin learning.</p>
              </div>
            </div>
          </div>
        )}
      </div>

      <UnlockAnimation
        showUnlockAnimation={showUnlockAnimation}
        unlockedModuleName={unlockedModuleName}
        onClose={() => setShowUnlockAnimation(false)}
      />

      <CelebrationModal
        showCelebration={showCelebration}
        timeSpent={timeSpent}
        engagementScore={engagementScore}
        readingProgress={readingProgress}
        newBadgesEarned={newBadgesEarned}
        onClose={closeCelebration}
      />

      {/* Module Progress Requirements Modal */}
      <AnimatePresence>
        {showModuleProgressModal && moduleProgressInfo && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-end sm:items-center justify-center z-50 p-0 sm:p-4"
            role="presentation"
            onClick={() => setShowModuleProgressModal(false)}
          >
            <motion.div
              initial={{ scale: 0.95, y: 40 }}
              animate={{ scale: 1, y: 0 }}
              exit={{ scale: 0.95, y: 40 }}
              className="bg-gray-900 border border-gray-700/80 rounded-t-2xl sm:rounded-2xl w-full sm:max-w-md shadow-2xl max-h-[90vh] sm:max-h-[88vh] flex flex-col overflow-hidden"
              ref={moduleProgressModalRef}
              role="dialog"
              aria-modal="true"
              aria-labelledby="module-progress-title"
              onClick={(e) => e.stopPropagation()}
            >
              {/* Drag handle (mobile only) */}
              <div className="flex-shrink-0 flex justify-center pt-3 pb-1 sm:hidden">
                <div className="w-10 h-1 rounded-full bg-gray-600" />
              </div>

              {/* Scrollable body */}
              <div className="overflow-y-auto flex-1 px-4 sm:px-6 pb-4 sm:pb-6 pt-2 sm:pt-4">
                {/* Header */}
                <div className="flex items-center justify-between mb-4">
                  <div className="flex items-center gap-2 sm:gap-3 min-w-0">
                    <div className="flex-shrink-0 p-2 bg-yellow-500/20 rounded-lg">
                      <AlertCircle className="h-5 w-5 sm:h-6 sm:w-6 text-yellow-500" />
                    </div>
                    <h3 id="module-progress-title" className="text-base sm:text-lg font-bold text-white truncate">Almost There!</h3>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setShowModuleProgressModal(false)}
                    className="flex-shrink-0 ml-2 text-gray-400 hover:text-white hover:bg-gray-800 h-8 w-8 p-0"
                    aria-label="Close module progress dialog"
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>

                {/* Module Info */}
                <div className="mb-4">
                  <p className="text-gray-300 text-sm leading-relaxed mb-1.5">
                    You've completed all lessons in{' '}
                    <span className="text-white font-semibold break-words">{moduleProgressInfo.moduleName}</span>!
                  </p>
                  <p className="text-gray-400 text-sm leading-relaxed">
                    To unlock{' '}
                    <span className="text-blue-400 font-medium break-words">{moduleProgressInfo.nextModuleName}</span>
                    , you need to reach the passing score.
                  </p>
                </div>

                {/* Score Progress */}
                <div className="bg-gray-800/50 rounded-xl p-3 sm:p-4 mb-4 border border-gray-700/50">
                  <div className="flex justify-between items-center mb-2 gap-2">
                    <span className="text-gray-400 text-xs sm:text-sm">Current Module Score</span>
                    <span className={`font-bold text-sm sm:text-base tabular-nums flex-shrink-0 ${moduleProgressInfo.currentScore >= moduleProgressInfo.requiredScore ? 'text-green-400' : 'text-yellow-400'}`}>
                      {moduleProgressInfo.currentScore.toFixed(1)}%
                    </span>
                  </div>
                  {/* Progress bar with required marker */}
                  <div className="relative w-full mb-3">
                    <div className="w-full bg-gray-700 rounded-full h-3">
                      <div
                        className={`h-3 rounded-full transition-all duration-500 ${
                          moduleProgressInfo.currentScore >= moduleProgressInfo.requiredScore
                            ? 'bg-green-500'
                            : moduleProgressInfo.currentScore >= 60
                              ? 'bg-yellow-500'
                              : 'bg-red-500'
                        }`}
                        style={{ width: `${Math.min(100, moduleProgressInfo.currentScore)}%` }}
                      />
                    </div>
                    {/* Required score tick */}
                    <div
                      className="absolute top-0 h-3 w-0.5 bg-green-400 rounded-full"
                      style={{ left: `${moduleProgressInfo.requiredScore}%` }}
                    />
                  </div>
                  <div className="flex justify-between text-xs text-gray-500">
                    <span>0%</span>
                    <span className="text-green-400 font-medium">Required: {moduleProgressInfo.requiredScore}%</span>
                    <span>100%</span>
                  </div>
                </div>

                {/* Score Breakdown - Dynamic weights */}
                <div className="mb-4">
                  <h4 className="text-white font-semibold text-sm mb-2.5 flex items-center gap-2 flex-wrap">
                    <span>Score Breakdown</span>
                    {moduleProgressInfo.assessmentInfo?.isReadingOnly && (
                      <span className="text-xs bg-blue-500/20 text-blue-300 px-2 py-0.5 rounded-full">Reading Only</span>
                    )}
                  </h4>
                  <div className="space-y-2.5 rounded-xl bg-gray-800/40 border border-gray-700/40 px-3 py-2.5">
                    {/* Reading & Engagement - Always shown */}
                    {(moduleProgressInfo.weights?.courseContribution || 0) > 0 && (
                      <div className="flex items-center justify-between gap-3 text-sm">
                        <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                          <span className="truncate">Reading & Engagement</span>
                          <span className="flex-shrink-0 text-gray-500 text-xs">({moduleProgressInfo.weights?.courseContribution || 10}%)</span>
                        </span>
                        <span className={`font-semibold flex-shrink-0 tabular-nums ${moduleProgressInfo.breakdown.courseContribution >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                          {moduleProgressInfo.breakdown.courseContribution.toFixed(0)}%
                        </span>
                      </div>
                    )}

                    {/* Quiz Score - Only shown if available */}
                    {(moduleProgressInfo.weights?.quizzes || 0) > 0 && (
                      <div className="flex items-center justify-between gap-3 text-sm">
                        <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                          <span className="truncate">Quiz Score</span>
                          <span className="flex-shrink-0 text-gray-500 text-xs">({moduleProgressInfo.weights?.quizzes || 30}%)</span>
                        </span>
                        <span className={`font-semibold flex-shrink-0 tabular-nums ${moduleProgressInfo.breakdown.quizzes >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                          {moduleProgressInfo.breakdown.quizzes.toFixed(0)}%
                        </span>
                      </div>
                    )}

                    {/* Assignments - Only shown if available */}
                    {(moduleProgressInfo.weights?.assignments || 0) > 0 && (
                      <div className="flex items-center justify-between gap-3 text-sm">
                        <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                          <span className="truncate">Assignments</span>
                          <span className="flex-shrink-0 text-gray-500 text-xs">({moduleProgressInfo.weights?.assignments || 40}%)</span>
                        </span>
                        <span className={`font-semibold flex-shrink-0 tabular-nums ${moduleProgressInfo.breakdown.assignments >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                          {moduleProgressInfo.breakdown.assignments.toFixed(0)}%
                        </span>
                      </div>
                    )}

                    {/* Project Score - Only shown if the module has projects */}
                    {(moduleProgressInfo.weights?.projects || 0) > 0 && (
                      <div className="flex items-center justify-between gap-3 text-sm">
                        <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                          <span className="truncate">Project Score</span>
                          <span className="flex-shrink-0 text-gray-500 text-xs">({moduleProgressInfo.weights?.projects}%)</span>
                        </span>
                        <span className={`font-semibold flex-shrink-0 tabular-nums ${(moduleProgressInfo.breakdown.projects || 0) >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                          {(moduleProgressInfo.breakdown.projects || 0).toFixed(0)}%
                        </span>
                      </div>
                    )}

                    {/* Final Assessment - Only shown if available */}
                    {(moduleProgressInfo.weights?.finalAssessment || 0) > 0 && (
                      <div className="flex items-center justify-between gap-3 text-sm">
                        <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                          <span className="truncate">Final Assessment</span>
                          <span className="flex-shrink-0 text-gray-500 text-xs">({moduleProgressInfo.weights?.finalAssessment || 20}%)</span>
                        </span>
                        <span className={`font-semibold flex-shrink-0 tabular-nums ${moduleProgressInfo.breakdown.finalAssessment >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                          {moduleProgressInfo.breakdown.finalAssessment.toFixed(0)}%
                        </span>
                      </div>
                    )}
                  </div>
                </div>

                {/* Missing Items */}
                {moduleProgressInfo.missingItems.length > 0 && (
                  <div className="mb-4">
                    <h4 className="text-white font-semibold text-sm mb-2">Areas to Improve</h4>
                    <div className="bg-yellow-500/10 border border-yellow-500/30 rounded-xl p-3">
                      <ul className="space-y-1.5">
                        {moduleProgressInfo.missingItems.map((item, index) => (
                          <li key={index} className="text-yellow-300 text-xs sm:text-sm leading-snug">{item}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}

                {/* Tips */}
                <div className="bg-blue-500/10 border border-blue-500/30 rounded-xl p-3 mb-4">
                  <h4 className="text-blue-400 font-semibold text-sm mb-2">Tips to Improve</h4>
                  <ul className="text-blue-300 text-xs sm:text-sm space-y-1.5">
                    <li>• Retake quizzes to improve your score</li>
                    <li>• Complete all assignments with best effort</li>
                    <li>• Read through lesson content thoroughly</li>
                    <li>• Take the final assessment when ready</li>
                  </ul>
                </div>

                {/* Action Buttons */}
                <div className="flex flex-col-reverse sm:flex-row gap-2.5 sm:gap-3">
                  <Button
                    variant="outline"
                    className="flex-1 border-gray-600 text-gray-300 hover:bg-gray-800 h-10 sm:h-11 text-sm"
                    onClick={() => setShowModuleProgressModal(false)}
                  >
                    Close
                  </Button>
                  <Button
                    className="flex-1 bg-blue-600 hover:bg-blue-700 text-white h-10 sm:h-11 text-sm"
                    onClick={() => {
                      setShowModuleProgressModal(false);
                      // Scroll to top to review content
                      if (contentRef.current) {
                        contentRef.current.scrollTo({ top: 0, behavior: 'smooth' });
                      }
                    }}
                  >
                    Review Content
                  </Button>
                </div>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Enhanced Locked Module Requirements Modal */}
      <Dialog open={showLockedModuleModal} onOpenChange={setShowLockedModuleModal}>
        <DialogContent className="bg-gradient-to-br from-gray-900 via-gray-800 to-gray-900 border-gray-700 text-white max-w-lg sm:max-w-2xl lg:max-w-4xl xl:max-w-5xl w-full max-h-[90vh] overflow-hidden">
          <DialogHeader className="pb-2 border-b border-gray-700/50">
            <DialogTitle className="flex items-center gap-3 text-xl sm:text-2xl lg:text-3xl">
              <div className="p-2 bg-orange-500/20 rounded-lg">
                <Lock className="h-6 w-6 sm:h-7 sm:w-7 lg:h-8 lg:w-8 text-orange-400" />
              </div>
              <div className="flex flex-col">
                <span className="font-bold bg-gradient-to-r from-orange-400 to-red-400 bg-clip-text text-transparent">
                  Module Locked
                </span>
                <span className="text-sm sm:text-base lg:text-lg font-normal text-gray-300">
                  Complete requirements to unlock
                </span>
              </div>
            </DialogTitle>
          </DialogHeader>
          
          <div className="overflow-y-auto max-h-[calc(90vh-8rem)] pr-2 custom-scrollbar">
            {lockedModuleInfo && (
              <div className="space-y-4 sm:space-y-6 py-4">
                {/* Target Module - Enhanced */}
                <motion.div 
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.1 }}
                  className="bg-gradient-to-r from-blue-900/30 to-indigo-900/30 rounded-xl p-4 sm:p-6 border border-blue-700/50 backdrop-blur-sm"
                >
                  <div className="flex items-start gap-3 mb-3">
                    <div className="p-2 bg-blue-500/20 rounded-lg shrink-0">
                      <Target className="h-5 w-5 sm:h-6 sm:w-6 text-blue-400" />
                    </div>
                    <div className="flex-1 min-w-0">
                      <span className="text-sm sm:text-base text-blue-300 font-medium block mb-1">
                        Module you want to unlock
                      </span>
                      <h3 className="text-lg sm:text-xl lg:text-2xl font-bold text-white break-words">
                        Module {lockedModuleInfo.moduleIndex + 1}: {lockedModuleInfo.moduleTitle}
                      </h3>
                      <div className="flex flex-wrap items-center gap-2 mt-2">
                        <div className="bg-blue-500/10 px-3 py-1 rounded-full border border-blue-500/30">
                          <span className="text-xs sm:text-sm text-blue-300 font-medium">Currently locked</span>
                        </div>
                        <div className="bg-yellow-500/10 px-3 py-1 rounded-full border border-yellow-500/30">
                          <span className="text-xs sm:text-sm text-yellow-300 font-medium">Pending requirements</span>
                        </div>
                      </div>
                    </div>
                  </div>
                </motion.div>

                {/* Previous Module Requirements - Enhanced */}
                <motion.div 
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.2 }}
                  className="bg-gradient-to-r from-orange-900/30 to-red-900/30 rounded-xl p-4 sm:p-6 border border-orange-700/50 backdrop-blur-sm"
                >
                  <div className="flex items-start gap-3 mb-4">
                    <div className="p-2 bg-orange-500/20 rounded-lg shrink-0">
                      <AlertCircle className="h-5 w-5 sm:h-6 sm:w-6 text-orange-400" />
                    </div>
                    <div className="flex-1 min-w-0">
                      <span className="text-sm sm:text-base text-orange-300 font-bold block mb-1">
                        Requirements to unlock
                      </span>
                      <p className="text-sm sm:text-base text-gray-300 mb-4">
                        Complete <span className="text-white font-bold bg-gradient-to-r from-yellow-400 to-orange-400 bg-clip-text text-transparent">
                          Module {lockedModuleInfo.moduleIndex}: {lockedModuleInfo.previousModuleTitle}
                        </span> with a passing score.
                      </p>
                    </div>
                  </div>

                  {/* Enhanced Progress Section */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4 sm:gap-6">
                    {/* Lessons Progress - Enhanced */}
                    <div className="bg-gray-800/50 rounded-lg p-4 border border-gray-700/50">
                      <div className="flex justify-between items-center mb-3">
                        <div className="flex items-center gap-2">
                          <BookOpen className="h-4 w-4 text-blue-400" />
                          <span className="text-sm sm:text-base text-gray-300 font-medium">Lessons</span>
                        </div>
                        <div className={`px-3 py-1 rounded-full text-xs sm:text-sm font-bold ${
                          lockedModuleInfo.previousModuleLessonsCompleted === lockedModuleInfo.previousModuleTotalLessons 
                            ? 'bg-green-500/20 text-green-400 border border-green-500/30' 
                            : 'bg-yellow-500/20 text-yellow-400 border border-yellow-500/30'
                        }`}>
                          {lockedModuleInfo.previousModuleLessonsCompleted}/{lockedModuleInfo.previousModuleTotalLessons}
                        </div>
                      </div>
                      <Progress 
                        value={(lockedModuleInfo.previousModuleLessonsCompleted / lockedModuleInfo.previousModuleTotalLessons) * 100} 
                        className="h-3 bg-gray-700 mb-2"
                      />
                      <div className="text-xs text-gray-400">
                        {Math.round((lockedModuleInfo.previousModuleLessonsCompleted / lockedModuleInfo.previousModuleTotalLessons) * 100)}% Complete
                      </div>
                    </div>

                    {/* Score Progress - Enhanced */}
                    <div className="bg-gray-800/50 rounded-lg p-4 border border-gray-700/50">
                      <div className="flex justify-between items-center mb-3">
                        <div className="flex items-center gap-2">
                          <Award className="h-4 w-4 text-purple-400" />
                          <span className="text-sm sm:text-base text-gray-300 font-medium">Score</span>
                        </div>
                        <div className={`px-3 py-1 rounded-full text-xs sm:text-sm font-bold ${
                          (lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore) >= lockedModuleInfo.requiredScore 
                            ? 'bg-green-500/20 text-green-400 border border-green-500/30' 
                            : 'bg-red-500/20 text-red-400 border border-red-500/30'
                        }`}>
                          {(lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore).toFixed(1)}%
                        </div>
                      </div>
                      <div className="relative mb-2">
                        <Progress 
                          value={Math.min(100, lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore)} 
                          className="h-3 bg-gray-700"
                        />
                        {/* Enhanced threshold marker */}
                        <div 
                          className="absolute top-0 w-1 h-3 bg-green-400 rounded-r-sm shadow-sm"
                          style={{ left: `${lockedModuleInfo.requiredScore}%` }}
                        />
                        <div 
                          className="absolute -top-6 transform -translate-x-1/2 text-xs text-green-400 font-medium"
                          style={{ left: `${lockedModuleInfo.requiredScore}%` }}
                        >
                          {lockedModuleInfo.requiredScore}%
                        </div>
                      </div>
                      <div className="text-xs text-gray-400">
                        Required: {lockedModuleInfo.requiredScore}% minimum
                      </div>
                    </div>
                  </div>

                  {/* Score Breakdown - same dynamic weights as "Almost There!" modal */}
                  {lockedModulePrevScoreBreakdown && (
                    <div className="mt-4">
                      <h4 className="text-gray-300 text-xs sm:text-sm font-semibold mb-2 flex items-center gap-2 flex-wrap">
                        <span>Score Breakdown</span>
                        {lockedModulePrevScoreBreakdown.assessment_info?.is_reading_only && (
                          <span className="text-xs bg-blue-500/20 text-blue-300 px-2 py-0.5 rounded-full">Reading Only</span>
                        )}
                      </h4>
                      <div className="space-y-2 rounded-xl bg-gray-800/40 border border-gray-700/40 px-3 py-2.5">
                        {(lockedModulePrevScoreBreakdown.breakdown.course_contribution.weight || 0) > 0 && (
                          <div className="flex items-center justify-between gap-3 text-sm">
                            <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                              <span className="truncate">Reading &amp; Engagement</span>
                              <span className="flex-shrink-0 text-gray-500 text-xs">({lockedModulePrevScoreBreakdown.breakdown.course_contribution.weight}%)</span>
                            </span>
                            <span className={`font-semibold flex-shrink-0 tabular-nums ${lockedModulePrevScoreBreakdown.breakdown.course_contribution.score >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                              {lockedModulePrevScoreBreakdown.breakdown.course_contribution.score.toFixed(0)}%
                            </span>
                          </div>
                        )}
                        {(lockedModulePrevScoreBreakdown.breakdown.quizzes.weight || 0) > 0 && (
                          <div className="flex items-center justify-between gap-3 text-sm">
                            <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                              <span className="truncate">Quiz Score</span>
                              <span className="flex-shrink-0 text-gray-500 text-xs">({lockedModulePrevScoreBreakdown.breakdown.quizzes.weight}%)</span>
                            </span>
                            <span className={`font-semibold flex-shrink-0 tabular-nums ${lockedModulePrevScoreBreakdown.breakdown.quizzes.score >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                              {lockedModulePrevScoreBreakdown.breakdown.quizzes.score.toFixed(0)}%
                            </span>
                          </div>
                        )}
                        {(lockedModulePrevScoreBreakdown.breakdown.assignments.weight || 0) > 0 && (
                          <div className="flex items-center justify-between gap-3 text-sm">
                            <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                              <span className="truncate">Assignments</span>
                              <span className="flex-shrink-0 text-gray-500 text-xs">({lockedModulePrevScoreBreakdown.breakdown.assignments.weight}%)</span>
                            </span>
                            <span className={`font-semibold flex-shrink-0 tabular-nums ${lockedModulePrevScoreBreakdown.breakdown.assignments.score >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                              {lockedModulePrevScoreBreakdown.breakdown.assignments.score.toFixed(0)}%
                            </span>
                          </div>
                        )}
                        {(lockedModulePrevScoreBreakdown.breakdown.projects?.weight || 0) > 0 && (
                          <div className="flex items-center justify-between gap-3 text-sm">
                            <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                              <span className="truncate">Project Score</span>
                              <span className="flex-shrink-0 text-gray-500 text-xs">({lockedModulePrevScoreBreakdown.breakdown.projects?.weight}%)</span>
                            </span>
                            <span className={`font-semibold flex-shrink-0 tabular-nums ${(lockedModulePrevScoreBreakdown.breakdown.projects?.score || 0) >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                              {(lockedModulePrevScoreBreakdown.breakdown.projects?.score || 0).toFixed(0)}%
                            </span>
                          </div>
                        )}
                        {(lockedModulePrevScoreBreakdown.breakdown.final_assessment.weight || 0) > 0 && (
                          <div className="flex items-center justify-between gap-3 text-sm">
                            <span className="text-gray-400 flex items-center gap-1.5 min-w-0">
                              <span className="truncate">Final Assessment</span>
                              <span className="flex-shrink-0 text-gray-500 text-xs">({lockedModulePrevScoreBreakdown.breakdown.final_assessment.weight}%)</span>
                            </span>
                            <span className={`font-semibold flex-shrink-0 tabular-nums ${lockedModulePrevScoreBreakdown.breakdown.final_assessment.score >= MODULE_PASSING_THRESHOLD ? 'text-green-400' : 'text-yellow-400'}`}>
                              {lockedModulePrevScoreBreakdown.breakdown.final_assessment.score.toFixed(0)}%
                            </span>
                          </div>
                        )}
                      </div>
                    </div>
                  )}

                  {/* Detailed Action Items - Enhanced */}
                  <div className="mt-6 pt-4 border-t border-orange-700/30">
                    <h4 className="text-orange-300 text-sm sm:text-base font-bold mb-4 flex items-center gap-2">
                      Action items
                    </h4>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      {lockedModuleInfo.previousModuleLessonsCompleted < lockedModuleInfo.previousModuleTotalLessons && (
                        <div className="flex items-start gap-3 bg-red-900/20 p-3 rounded-lg border border-red-700/30">
                          <div className="w-2 h-2 rounded-full bg-red-400 mt-2 shrink-0" />
                          <div>
                            <p className="text-sm sm:text-base text-red-300 font-medium">
                              Complete {lockedModuleInfo.previousModuleTotalLessons - lockedModuleInfo.previousModuleLessonsCompleted} more lesson(s)
                            </p>
                            <p className="text-xs text-red-400/70">
                              All lessons must be completed to proceed
                            </p>
                          </div>
                        </div>
                      )}
                      {/* Named blockers from the backend eligibility check —
                          a lesson can show "completed" yet fail the live
                          re-check (score/requirements), so list each one
                          with what is actually missing. */}
                      {failedLessonsFromEligibility(lockedModuleEligibility).length > 0 && (
                        <div className="sm:col-span-2 bg-red-900/20 p-3 rounded-lg border border-red-700/30">
                          <div className="flex items-start gap-3">
                            <div className="w-2 h-2 rounded-full bg-red-400 mt-2 shrink-0" />
                            <div className="min-w-0 flex-1">
                              <p className="text-sm sm:text-base text-red-300 font-medium">
                                Lessons blocking this unlock
                              </p>
                              <p className="text-xs text-red-400/70 mb-2">
                                Completed lessons are re-checked live — here is exactly what is missing
                              </p>
                              <ul className="space-y-2">
                                {failedLessonsFromEligibility(lockedModuleEligibility).map((lesson) => {
                                  const lessonScore = lesson.score ?? lesson.current_score;
                                  return (
                                    <li key={lesson.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
                                      <span className="text-white font-medium truncate max-w-[14rem]">
                                        {lesson.title || `Lesson ${lesson.id}`}
                                      </span>
                                      <span
                                        className={`px-1.5 py-0.5 rounded border text-[11px] font-medium ${
                                          lesson.completed === true
                                            ? 'bg-yellow-500/10 text-yellow-300 border-yellow-500/30'
                                            : 'bg-red-500/10 text-red-300 border-red-500/30'
                                        }`}
                                      >
                                        {lesson.completed === true
                                          ? 'Completed — re-check failed'
                                          : 'Not completed'}
                                      </span>
                                      <span className="text-red-200/80">
                                        {summarizeRequirementLabels(lesson.requirements).join(', ')}
                                      </span>
                                      {typeof lessonScore === 'number' && (
                                        <span className="text-gray-400 tabular-nums">
                                          {lessonScore.toFixed(0)}% / 80%
                                        </span>
                                      )}
                                    </li>
                                  );
                                })}
                              </ul>
                            </div>
                          </div>
                        </div>
                      )}
                      {(lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore) < lockedModuleInfo.requiredScore && (
                        <div className="flex items-start gap-3 bg-orange-900/20 p-3 rounded-lg border border-orange-700/30">
                          <div className="w-2 h-2 rounded-full bg-orange-400 mt-2 shrink-0" />
                          <div>
                            <p className="text-sm sm:text-base text-orange-300 font-medium">
                              Improve score by {(lockedModuleInfo.requiredScore - (lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore)).toFixed(1)}%
                            </p>
                            <p className="text-xs text-orange-400/70">
                              Retake quizzes or improve assignments
                            </p>
                          </div>
                        </div>
                      )}
                      {lockedModuleInfo.previousModuleLessonsCompleted === lockedModuleInfo.previousModuleTotalLessons && 
                       (lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore) >= lockedModuleInfo.requiredScore &&
                       (!lockedModuleEligibility || lockedModuleEligibility.eligible) && (
                        <div className="flex items-start gap-3 bg-green-900/20 p-3 rounded-lg border border-green-700/30 sm:col-span-2">
                          <CheckCircle className="h-5 w-5 text-green-400 shrink-0 mt-0.5" />
                          <div>
                            <p className="text-sm sm:text-base text-green-300 font-bold">
                              All requirements met.
                            </p>
                            <p className="text-xs text-green-400/70">
                              Module should unlock automatically. Try refreshing or click unlock below.
                            </p>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </motion.div>

                {/* Enhanced Eligibility Insights */}
                <motion.div 
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.25 }}
                  className="bg-gradient-to-r from-slate-900/40 to-slate-800/30 rounded-lg p-4 sm:p-6 border border-slate-700/40 backdrop-blur-sm"
                >
                  <div className="flex items-center justify-between mb-3">
                    <h4 className="text-slate-200 font-bold text-sm sm:text-base">Eligibility Overview</h4>
                    {lockedModuleEligibilityLoading && (
                      <span className="text-xs text-slate-400">Loading…</span>
                    )}
                  </div>
                  {lockedModuleEligibility && (
                    <div className="space-y-3">
                      {/* Previous Module Info */}
                      {lockedModuleEligibility.previous_module && (
                        <div className="text-xs text-slate-400 mb-2">
                          Checking: <span className="text-slate-200 font-semibold">{lockedModuleEligibility.previous_module.title}</span>
                        </div>
                      )}
                      
                      <div className="flex flex-wrap gap-2">
                        <span className={`px-2 py-1 text-xs rounded border ${lockedModuleEligibility.eligible ? 'bg-green-500/10 text-green-300 border-green-600/30' : 'bg-yellow-500/10 text-yellow-300 border-yellow-600/30'}`}>
                          {lockedModuleEligibility.eligible ? 'Eligible' : 'Not Eligible'}
                        </span>
                        <span className="px-2 py-1 text-xs rounded border bg-slate-700/40 text-slate-300 border-slate-600/40">
                          Score: {Math.round(lockedModuleEligibility.total_score || 0)}% / {Math.round(lockedModuleEligibility.required_score || MODULE_PASSING_THRESHOLD)}%
                        </span>
                        {lockedModuleEligibility.can_preview && (
                          <span className="px-2 py-1 text-xs rounded border bg-blue-500/10 text-blue-300 border-blue-600/30">Preview Allowed</span>
                        )}
                      </div>
                      
                      {/* Detailed Lesson Status */}
                      {lockedModuleEligibility.lesson_requirements && (
                        <div className="text-xs text-slate-300">
                          <div className="flex items-center gap-2">
                            <div className="flex items-center gap-1">
                              <div className={`w-2 h-2 rounded-full ${lockedModuleEligibility.lesson_requirements.all_lessons_passed ? 'bg-green-400' : 'bg-yellow-400'}`} />
                              <span>
                                Lessons: {lockedModuleEligibility.lesson_requirements.passed_count || 0} / {lockedModuleEligibility.lesson_requirements.total_count || 0} passed
                              </span>
                            </div>
                          </div>
                        </div>
                      )}
                      
                      {Array.isArray(lockedModuleEligibility.recommendations) && lockedModuleEligibility.recommendations.length > 0 && (
                        <div>
                          <p className="text-xs text-slate-300 mb-2">Recommendations:</p>
                          <ul className="list-disc list-inside text-xs text-slate-300 space-y-1">
                            {lockedModuleEligibility.recommendations.map((rec: string, idx: number) => (
                              <li key={idx}>{rec}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  )}
                </motion.div>

                {/* Enhanced Tips Section */}
                <motion.div 
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.3 }}
                  className="bg-gradient-to-r from-blue-900/30 to-cyan-900/30 rounded-lg p-4 sm:p-6 border border-blue-700/30 backdrop-blur-sm"
                >
                  <h4 className="text-blue-400 font-bold text-sm sm:text-base mb-3 flex items-center gap-2">
                    Pro tips to improve your score
                  </h4>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div className="flex items-start gap-3">
                      <div className="w-2 h-2 rounded-full bg-blue-400 mt-2 shrink-0" />
                      <div>
                        <p className="text-sm sm:text-base text-blue-300 font-medium">Master the Quizzes</p>
                        <p className="text-xs text-blue-400/70">Aim for 70%+ on all quiz attempts</p>
                      </div>
                    </div>
                    <div className="flex items-start gap-3">
                      <div className="w-2 h-2 rounded-full bg-blue-400 mt-2 shrink-0" />
                      <div>
                        <p className="text-sm sm:text-base text-blue-300 font-medium">Excel in Assignments</p>
                        <p className="text-xs text-blue-400/70">Submit high-quality work on time</p>
                      </div>
                    </div>
                    <div className="flex items-start gap-3">
                      <div className="w-2 h-2 rounded-full bg-blue-400 mt-2 shrink-0" />
                      <div>
                        <p className="text-sm sm:text-base text-blue-300 font-medium">Deep Learning</p>
                        <p className="text-xs text-blue-400/70">Read all content thoroughly for better understanding</p>
                      </div>
                    </div>
                    <div className="flex items-start gap-3">
                      <div className="w-2 h-2 rounded-full bg-blue-400 mt-2 shrink-0" />
                      <div>
                        <p className="text-sm sm:text-base text-blue-300 font-medium">Stay Engaged</p>
                        <p className="text-xs text-blue-400/70">Participate actively in all lesson activities</p>
                      </div>
                    </div>
                  </div>
                </motion.div>

                {/* Enhanced Action Buttons */}
                <motion.div 
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.4 }}
                  className="space-y-3"
                >
                  {/* Unlock Button - shown when the backend says eligible, or
                      (eligibility not loaded yet) the local counts say ready */}
                  {(lockedModuleEligibility?.eligible ||
                    (!lockedModuleEligibility &&
                     lockedModuleInfo.previousModuleLessonsCompleted === lockedModuleInfo.previousModuleTotalLessons &&
                     (lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore) >= lockedModuleInfo.requiredScore)) && (
                    <Button
                      className="w-full bg-gradient-to-r from-green-600 to-emerald-600 hover:from-green-700 hover:to-emerald-700 text-white font-bold py-3 sm:py-4 text-sm sm:text-base transition-all duration-200 shadow-lg hover:shadow-xl"
                      disabled={modalUnlocking}
                      onClick={async () => {
                        try {
                          if (modalUnlocking) return;
                          setModalUnlocking(true);
                          // Call enhanced API to unlock the target module
                          console.log(`🔓 Manually unlocking module ${lockedModuleInfo.moduleId} via enhanced API`);
                          const result = await EnhancedModuleUnlockService.attemptModuleUnlock(lockedModuleInfo.moduleId);
                          console.log('🔓 Unlock result (enhanced):', result);
                          
                          // Refresh progress data
                          await progressiveLearning.refreshProgress();
                          
                          // Close modal
                          setShowLockedModuleModal(false);
                          
                          // Show success toast or navigate to the unlocked module
                          if (result?.success) {
                            // Navigate to the newly unlocked module's first lesson
                            const unlockedModule = courseModules.find((m: any) => m.id === lockedModuleInfo.moduleId);
                            const unlockedModuleLessons = unlockedModule?.lessons || [];
                            if (unlockedModuleLessons.length > 0) {
                              handleLessonSelect(unlockedModuleLessons[0].id, lockedModuleInfo.moduleId);
                              handleModuleUnlock(lockedModuleInfo.moduleTitle);
                            }
                          } else {
                            // Extract and show detailed error in modal dialog
                            const errorInfo = EnhancedModuleUnlockService.extractUnlockError(result);
                            setUnlockErrorInfo(errorInfo);
                            setUnlockTargetModuleId(lockedModuleInfo.moduleId);
                            setShowUnlockErrorDialog(true);
                            // Keep modal open so user can see the error dialog
                          }
                        } catch (error: any) {
                          console.error('Failed to unlock module:', error);
                          // Still try to refresh and check if it was already unlocked
                          await progressiveLearning.refreshProgress();
                        } finally {
                          setModalUnlocking(false);
                        }
                      }}
                    >
                      <div className="flex items-center justify-center gap-2 sm:gap-3">
                        <Unlock className="h-4 w-4 sm:h-5 sm:w-5" />
                        <span>Unlock Module {lockedModuleInfo.moduleIndex + 1}</span>
                      </div>
                    </Button>
                  )}

                  {/* Not eligible + named blockers: open the detailed dialog
                      (it lists every failed lesson and its requirements) even
                      though the Unlock button itself is hidden. */}
                  {lockedModuleEligibility && !lockedModuleEligibility.eligible &&
                   failedLessonsFromEligibility(lockedModuleEligibility).length > 0 && (
                    <Button
                      className="w-full border border-orange-600/60 bg-gray-900 text-orange-300 hover:bg-gray-800 font-semibold py-3 sm:py-4 text-sm sm:text-base transition-all duration-200"
                      onClick={() => {
                        setUnlockErrorInfo(buildUnlockErrorInfo(lockedModuleEligibility));
                        setUnlockTargetModuleId(lockedModuleInfo.moduleId);
                        setShowUnlockErrorDialog(true);
                      }}
                    >
                      <div className="flex items-center justify-center gap-2 sm:gap-3">
                        <AlertCircle className="h-4 w-4 sm:h-5 sm:w-5" />
                        <span>
                          See exactly what’s missing ({failedLessonsFromEligibility(lockedModuleEligibility).length} lesson{failedLessonsFromEligibility(lockedModuleEligibility).length === 1 ? '' : 's'})
                        </span>
                      </div>
                    </Button>
                  )}

                  {/* Go to Previous Module Button - Enhanced */}
                  <Button
                    className={`w-full font-medium py-3 sm:py-4 text-sm sm:text-base transition-all duration-200 ${
                      lockedModuleInfo.previousModuleLessonsCompleted === lockedModuleInfo.previousModuleTotalLessons && 
                      (lockedModulePrevScoreBreakdown?.cumulative_score ?? lockedModuleInfo.previousModuleScore) >= lockedModuleInfo.requiredScore
                        ? 'bg-gray-700 hover:bg-gray-600 text-gray-300 border border-gray-600'
                        : 'bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-700 hover:to-indigo-700 text-white shadow-lg hover:shadow-xl'
                    }`}
                    onClick={() => {
                      setShowLockedModuleModal(false);
                      // Navigate to the previous module's first incomplete lesson
                      if (lockedModuleInfo.previousModuleId) {
                        const previousModule = courseModules.find((m: any) => m.id === lockedModuleInfo.previousModuleId);
                        const previousModuleLessons = previousModule?.lessons || [];
                        if (previousModuleLessons.length > 0) {
                          // Find first incomplete lesson or first lesson
                          const firstIncompleteLesson = previousModuleLessons.find(
                            (l: any) => !lessonCompletionStatus[l.id]
                          ) || previousModuleLessons[0];
                          handleLessonSelect(firstIncompleteLesson.id, lockedModuleInfo.previousModuleId);
                        }
                      }
                    }}
                  >
                    <div className="flex items-center justify-center gap-2 sm:gap-3">
                      <ArrowRight className="h-4 w-4 sm:h-5 sm:w-5" />
                      <span>Go to Module {lockedModuleInfo.moduleIndex}: {lockedModuleInfo.previousModuleTitle}</span>
                    </div>
                  </Button>
                </motion.div>
              </div>
            )}
          </div>

          {/* Custom scrollbar styles */}
          <style jsx>{`
            .custom-scrollbar::-webkit-scrollbar {
              width: 6px;
            }
            .custom-scrollbar::-webkit-scrollbar-track {
              background: rgba(75, 85, 99, 0.3);
              border-radius: 3px;
            }
            .custom-scrollbar::-webkit-scrollbar-thumb {
              background: rgba(156, 163, 175, 0.5);
              border-radius: 3px;
            }
            .custom-scrollbar::-webkit-scrollbar-thumb:hover {
              background: rgba(156, 163, 175, 0.7);
            }
          `}</style>
        </DialogContent>
      </Dialog>

      <AnimatePresence>
        {certificateBlockedMessage && (
          <motion.div
            initial={{ opacity: 0, y: -100 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -100 }}
            className="fixed top-4 right-4 z-50"
            role="alert"
          >
            <div className="bg-gradient-to-r from-amber-500 to-orange-600 text-white rounded-xl p-6 shadow-2xl max-w-sm">
              <div className="flex items-center space-x-3">
                <div className="p-2 bg-white/20 rounded-full">
                  <Award className="h-6 w-6" />
                </div>
                <div>
                  <h4 className="font-bold text-lg">Certificate Pending</h4>
                  <p className="text-amber-100 text-sm">{certificateBlockedMessage}</p>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setCertificateBlockedMessage(null)}
                  className="text-white hover:bg-white/20"
                  aria-label="Dismiss certificate notice"
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence>
        {showCertificateNotification && (
          <motion.div
            initial={{ opacity: 0, y: -100 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -100 }}
            className="fixed top-4 right-4 z-50"
          >
            <div className="bg-gradient-to-r from-green-500 to-emerald-600 text-white rounded-xl p-6 shadow-2xl max-w-sm">
              <div className="flex items-center space-x-3">
                <div className="p-2 bg-white/20 rounded-full">
                  <Award className="h-6 w-6" />
                </div>
                <div>
                  <h4 className="font-bold text-lg">Course Completed!</h4>
                  <p className="text-green-100 text-sm">Your certificate is ready</p>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setShowCertificateNotification(false)}
                  className="text-white hover:bg-white/20"
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
              <div className="mt-4">
                <Link href="/student/certificates">
                  <Button variant="secondary" size="sm" className="w-full">
                    View Certificate
                  </Button>
                </Link>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Module Unlock Error Dialog */}
      {unlockErrorInfo && unlockTargetModuleId && (
        <ModuleUnlockErrorDialog
          open={showUnlockErrorDialog}
          onOpenChange={(open) => {
            setShowUnlockErrorDialog(open);
            if (!open) {
              setUnlockErrorInfo(null);
              setUnlockTargetModuleId(null);
            }
          }}
          targetModuleId={unlockTargetModuleId}
          errorInfo={unlockErrorInfo}
        />
      )}

    </div>
  );
};

export default LearningPage;
