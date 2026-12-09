'use client';
import { API_BASE_URL } from '@/lib/api-base';

import React, { useState, useEffect, useRef, useCallback } from 'react';
import applicationService from '@/services/api/application.service';
import waitlistService from '@/services/api/waitlist.service';
import { CourseApplication, ApplicationStatistics } from '@/services/api/types';
import type { CohortOption, CohortStatus } from '@/types/api';
import { getStatusBadgeStyles as getCohortBadgeStyles } from '@/utils/cohort-utils';
import { getSkillProfileLabel } from '@/utils/skillConfigFallback';
import AdvancedFilters from './AdvancedFilters';
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { Textarea } from '@/components/ui/textarea';
import { Label } from '@/components/ui/label';
import { Checkbox } from '@/components/ui/checkbox';
import { Alert, AlertDescription } from '@/components/ui/alert';
import {
  CheckCircle,
  XCircle,
  Clock,
  Download,
  Eye,
  Filter,
  Search,
  Users,
  TrendingUp,
  AlertCircle,
  ThumbsUp,
  ThumbsDown,
  Pause,
  RefreshCw,
  FileText,
  Send,
  CalendarDays,
  GraduationCap,
  Layers,
  ArrowRightLeft,
} from 'lucide-react';

// ─── Types ──────────────────────────────────────────────────────────────
interface CourseWithCohorts {
  id: number;
  title: string;
  applications_count: number;
  application_windows?: Array<{
    id: number;
    cohort_label?: string;
    status?: string;
    opens_at?: string;
    closes_at?: string;
    cohort_start?: string;
    cohort_end?: string;
    applications_count?: number;
  }>;
  no_window_applications_count?: number;
  cohort_label?: string;
}

export default function AdminApplicationsManager() {
  const [applications, setApplications] = useState<CourseApplication[]>([]);
  const [statistics, setStatistics] = useState<ApplicationStatistics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [courses, setCourses] = useState<CourseWithCohorts[]>([]);
  const [cohorts, setCohorts] = useState<CohortOption[]>([]);
  const [selectedCohortId, setSelectedCohortId] = useState<string>('all');
  const [selectedCourseId, setSelectedCourseId] = useState<string>('');
  const [courseSelected, setCourseSelected] = useState(false);
  
  // Add debounced search state
  const [searchInput, setSearchInput] = useState('');
  const searchTimeoutRef = useRef<NodeJS.Timeout>();
  
  const [filters, setFilters] = useState({
    status: 'all',
    course_id: '',
    cohort_label: '',
    application_window_id: '',
    search: '',
    sort_by: 'submission_date',
    sort_order: 'desc' as 'asc' | 'desc',
    page: 1,
    per_page: 20,
    // Advanced filter fields
    country: '',
    city: '',
    education_level: '',
    current_status: '',
    excel_skill_level: '',
    referral_source: '',
    date_from: '',
    date_to: '',
    min_score: '',
    max_score: '',
    score_type: 'final_rank_score',
  });

  // Debounced search function
  const debouncedSetSearch = useCallback((value: string) => {
    if (searchTimeoutRef.current) {
      clearTimeout(searchTimeoutRef.current);
    }
    
    searchTimeoutRef.current = setTimeout(() => {
      setFilters(prev => ({ ...prev, search: value, page: 1 }));
    }, 300); // 300ms delay
  }, []);

  // Handle search input changes
  const handleSearchChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const value = e.target.value;
    setSearchInput(value);
    debouncedSetSearch(value);
  };

  // Handle advanced filters change
  const handleAdvancedFiltersChange = (advancedFilters: any) => {
    setFilters(prev => ({
      ...prev,
      ...advancedFilters,
      page: 1 // Reset page when filters change
    }));
  };

  // Cleanup timeout on unmount
  useEffect(() => {
    return () => {
      if (searchTimeoutRef.current) {
        clearTimeout(searchTimeoutRef.current);
      }
    };
  }, []);

  const [selectedApplication, setSelectedApplication] = useState<CourseApplication | null>(null);
  const [detailModalOpen, setDetailModalOpen] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  
  const [notes, setNotes] = useState('');
  const [rejectionReason, setRejectionReason] = useState('');
  
  // Bulk action state
  const [selectedApplicationIds, setSelectedApplicationIds] = useState<number[]>([]);
  const [bulkActionModalOpen, setBulkActionModalOpen] = useState(false);
  const [bulkAction, setBulkAction] = useState<'approve' | 'reject' | 'waitlist' | null>(null);
  const [bulkRejectionReason, setBulkRejectionReason] = useState('');
  const [bulkCustomMessage, setBulkCustomMessage] = useState('');
  
  // Background task state
  const [taskInProgress, setTaskInProgress] = useState(false);
  const [taskProgress, setTaskProgress] = useState({ processed: 0, total: 0 });
  const [taskId, setTaskId] = useState<string | null>(null);
  const [taskResults, setTaskResults] = useState<any>(null);
  
  // Waitlist action state
  const [waitlistModalOpen, setWaitlistModalOpen] = useState(false);
  const [waitlistUpdateMessage, setWaitlistUpdateMessage] = useState('');
  // Migration state
  const [migrateModalOpen, setMigrateModalOpen] = useState(false);
  const [migrateNotes, setMigrateNotes] = useState('');
  const [migrateSendEmail, setMigrateSendEmail] = useState(true);
  const [nextCohortInfo, setNextCohortInfo] = useState<any>(null);
  const [loadingNextCohort, setLoadingNextCohort] = useState(false);
  const [resendEmailModalOpen, setResendEmailModalOpen] = useState(false);
  const [resendWithCredentials, setResendWithCredentials] = useState(false);
  const [resendCustomMessage, setResendCustomMessage] = useState('');
  
  // Status change state
  const [statusChangeModalOpen, setStatusChangeModalOpen] = useState(false);
  const [newStatus, setNewStatus] = useState<string>('');
  const [statusChangeReason, setStatusChangeReason] = useState('');
  
  // Custom email state
  const [customEmailModalOpen, setCustomEmailModalOpen] = useState(false);
  const [customEmailSubject, setCustomEmailSubject] = useState('');
  const [customEmailMessage, setCustomEmailMessage] = useState('');
  const [customEmailLoading, setCustomEmailLoading] = useState(false);
  
  // Background task tracking
  const [customEmailTaskId, setCustomEmailTaskId] = useState<string | null>(null);
  const [customEmailProgress, setCustomEmailProgress] = useState<{
    processed: number;
    total: number;
  } | null>(null);
  
  const [failedEmails, setFailedEmails] = useState<Array<{
    email: string;
    recipient_name: string;
    error: string;
    application_id?: number;
  }>>([]);
  const [showFailedEmailsModal, setShowFailedEmailsModal] = useState(false);
  const [retryEmailsLoading, setRetryEmailsLoading] = useState(false);

  useEffect(() => {
    if (courseSelected && filters.course_id) {
      loadApplications();
      loadStatistics();
    }
  }, [filters, courseSelected]);

  useEffect(() => {
    loadCourses();
  }, []);

  const loadCourses = async () => {
    try {
      const response = await applicationService.getCoursesForFiltering();
      const courseList: CourseWithCohorts[] = response.courses || [];
      console.log('[DEBUG-ADMIN] API response courses:', JSON.stringify(courseList.map(c => ({ id: c.id, title: c.title, windows: c.application_windows?.length || 0 }))));
      setCourses(courseList);

      // Build cohort options from actual application windows only
      const options: CohortOption[] = [];
      for (const course of courseList) {
        // Only create cohort cards for actual application windows
        if (course.application_windows && course.application_windows.length > 0) {
          for (const win of course.application_windows) {
            options.push({
              id: `window-${win.id}`,
              label: win.cohort_label || `Cohort ${win.id}`,
              courseId: course.id,
              courseTitle: course.title,
              applicationWindowId: win.id,
              status: (win.status || 'open') as CohortStatus,
              opensAt: win.opens_at || null,
              closesAt: win.closes_at || null,
              cohortStart: win.cohort_start || null,
              cohortEnd: win.cohort_end || null,
              applicationsCount: win.applications_count || 0,
            });
          }
        }
        // Applications not linked to any window (legacy / unassigned)
        const unassignedCount = course.no_window_applications_count || 
          ((!course.application_windows || course.application_windows.length === 0) ? course.applications_count : 0);
        if (unassignedCount > 0) {
          options.push({
            id: `unassigned-${course.id}`,
            label: 'Unassigned',
            courseId: course.id,
            courseTitle: course.title,
            status: 'closed' as CohortStatus,
            applicationsCount: unassignedCount,
          });
        }
      }
      console.log('[DEBUG-ADMIN] cohort options built:', JSON.stringify(options.map(o => ({ id: o.id, label: o.label, courseId: o.courseId }))));
      setCohorts(options);

      // Auto-select course if only one
      if (courseList.length === 1) {
        const course = courseList[0];
        setSelectedCourseId(course.id.toString());
        setCourseSelected(true);
        setFilters(prev => ({ ...prev, course_id: course.id.toString(), page: 1 }));
      }
    } catch (err) {
      console.error('[DEBUG-ADMIN] Failed to load courses:', err);
    }
  };

  const loadApplications = async () => {
    setLoading(true);
    setError(null);
    try {
      // Prepare filters object, excluding empty values
      const cleanFilters: any = {};
      Object.entries(filters).forEach(([key, value]) => {
        if (value !== '' && value !== 'all' && value !== undefined) {
          cleanFilters[key] = value;
        }
      });

      const response = await applicationService.listApplications(cleanFilters);
      
      setApplications(response.applications || []);
    } catch (err: any) {
      // Enhanced error handling
      if (err.message.includes('Invalid date format')) {
        setError('Invalid date format in filters. Please check your date inputs.');
      } else if (err.message.includes('Invalid score filter')) {
        setError('Invalid score filter. Please check your score range.');
      } else {
        setError(err.message || 'Failed to load applications');
      }
      console.error('Error loading applications:', err);
    } finally {
      setLoading(false);
    }
  };

  const loadStatistics = async () => {
    try {
      const stats = await applicationService.getStatistics({
        course_id: filters.course_id ? parseInt(filters.course_id) : undefined,
        application_window_id: filters.application_window_id === 'none' ? 'none' : (filters.application_window_id ? parseInt(filters.application_window_id) : undefined),
        cohort_label: filters.cohort_label || undefined,
      });
      setStatistics(stats);
    } catch (err) {
      console.error('Failed to load statistics:', err);
    }
  };

  const handleViewDetails = async (application: CourseApplication) => {
    setSelectedApplication(application);
    setNotes(application.admin_notes || '');
    setDetailModalOpen(true);
  };

  const handleConfirmBankTransfer = async (applicationId: number) => {
    if (!confirm('Confirm that you have received the bank transfer for this application?')) return;
    setActionLoading(true);
    setActionError(null);
    try {
      const token = localStorage.getItem('token') || sessionStorage.getItem('token') || '';
      const res = await fetch(
        `${API_BASE_URL}/applications/${applicationId}/confirm-bank-transfer`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
          body: JSON.stringify({ notes: 'Confirmed via admin panel' }),
        }
      );
      if (!res.ok) throw new Error('Failed to confirm bank transfer');
      await loadApplications();
    } catch (err: any) {
      setActionError(err.message || 'Failed to confirm bank transfer');
    } finally {
      setActionLoading(false);
    }
  };

  const handleApprove = async (applicationId: number) => {
    setActionLoading(true);
    setActionError(null);
    try {
      const result = await applicationService.approveApplication(applicationId);
      await loadApplications();
      await loadStatistics();
      setDetailModalOpen(false);
      setSelectedApplication(null);
      
      // Passwords are intentionally never returned to the browser. The
      // approval email contains the new credentials or the existing-account
      // reset option, depending on the account that was found.
      const accountMessage = result.new_account
        ? 'A new account was created and its temporary credentials were sent by email.'
        : 'The existing account was linked. Use the existing password or the reset option in the email.';
      alert(`✅ Application approved successfully!\n\nUsername: ${result.username || 'N/A'}\n${accountMessage}`);
    } catch (err: any) {
      // Handle specific error cases
      if (err.response?.status === 409) {
        const errorData = err.response?.data;
        const message = `⚠️ ${errorData.error}\n\n${errorData.details || ''}\n\n${errorData.action_taken || ''}`;
        setActionError(message);
        
        // If application was marked as approved, reload data
        if (errorData.application_status === 'approved') {
          await loadApplications();
          await loadStatistics();
        }
      } else if (err.response?.status === 400) {
        const errorData = err.response?.data;
        setActionError(`❌ ${errorData.error}\n${errorData.details || err.message}`);
      } else {
        setActionError(`❌ Failed to approve application\n${err.response?.data?.details || err.message}`);
      }
    } finally {
      setActionLoading(false);
    }
  };

  const handleReject = async (applicationId: number, reason: string) => {
    if (!reason.trim()) {
      setActionError('⚠️ Please provide a reason for rejection');
      return;
    }
    
    setActionLoading(true);
    setActionError(null);
    try {
      await applicationService.rejectApplication(applicationId, {
        rejection_reason: reason
      });
      await loadApplications();
      await loadStatistics();
      setDetailModalOpen(false);
      setSelectedApplication(null);
      setRejectionReason('');
      
      // Show success message
      alert('✅ Application rejected successfully. Notification email has been sent.');
    } catch (err: any) {
      if (err.response?.status === 400) {
        const errorData = err.response?.data;
        setActionError(`❌ ${errorData.error}\n${errorData.details || err.message}`);
      } else {
        setActionError(`❌ Failed to reject application\n${err.response?.data?.details || err.message}`);
      }
    } finally {
      setActionLoading(false);
    }
  };

  const handleWaitlist = async (applicationId: number) => {
    setActionLoading(true);
    setActionError(null);
    try {
      await applicationService.waitlistApplication(applicationId);
      await loadApplications();
      await loadStatistics();
      setDetailModalOpen(false);
      setSelectedApplication(null);
      
      // Show success message
      alert('✅ Application moved to waitlist successfully. Notification email has been sent.');
    } catch (err: any) {
      if (err.response?.status === 400) {
        const errorData = err.response?.data;
        setActionError(`❌ ${errorData.error}\n${errorData.details || err.message}`);
      } else {
        setActionError(`❌ Failed to waitlist application\n${err.response?.data?.details || err.message}`);
      }
    } finally {
      setActionLoading(false);
    }
  };

  const handleUpdateNotes = async (applicationId: number) => {
    setActionLoading(true);
    setActionError(null);
    try {
      await applicationService.updateNotes(applicationId, {
        admin_notes: notes
      });
      await loadApplications();
      setActionError(null);
      
      // Show success feedback
      const successMsg = document.createElement('div');
      successMsg.textContent = '✅ Notes saved';
      successMsg.className = 'fixed top-4 right-4 bg-green-500 text-white px-4 py-2 rounded shadow-lg z-50';
      document.body.appendChild(successMsg);
      setTimeout(() => successMsg.remove(), 2000);
    } catch (err: any) {
      setActionError(`❌ Failed to update notes\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleRecalculateScores = async (applicationId: number) => {
    setActionLoading(true);
    setActionError(null);
    try {
      const result = await applicationService.recalculateScores(applicationId);
      await loadApplications();
      if (selectedApplication) {
        const updated = await applicationService.getApplication(applicationId);
        setSelectedApplication(updated);
      }
      
      // Show updated scores
      alert(`✅ Scores recalculated!\n\nApplication Score: ${result.scores.application_score}\nReadiness Score: ${result.scores.readiness_score}\nCommitment Score: ${result.scores.commitment_score}\nRisk Score: ${result.scores.risk_score}\nFinal Rank: ${result.scores.final_rank}`);
    } catch (err: any) {
      setActionError(`❌ Failed to recalculate scores\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleExport = async () => {
    try {
      await applicationService.downloadExport({
        status: filters.status !== 'all' ? filters.status : undefined,
        course_id: filters.course_id || undefined,
        cohort_label: filters.cohort_label || undefined,
        application_window_id: filters.application_window_id === 'none' ? 'none' : (filters.application_window_id ? parseInt(filters.application_window_id) : undefined),
      });
    } catch (err: any) {
      setError(err.message || 'Failed to export applications');
    }
  };

  const handleCustomEmail = async () => {
    if (!customEmailSubject.trim() || !customEmailMessage.trim()) {
      setActionError('Subject and message are required');
      return;
    }

    setCustomEmailLoading(true);
    setActionError(null);
    
    try {
      // Start background task
      const result = await applicationService.sendCustomEmail({
        subject: customEmailSubject.trim(),
        message: customEmailMessage.trim(),
        course_id: filters.course_id ? parseInt(filters.course_id) : undefined,
        application_window_id: filters.application_window_id === 'none' ? 'none' : (filters.application_window_id ? parseInt(filters.application_window_id) : undefined),
        cohort_label: filters.cohort_label || undefined,
        status_filter: filters.status !== 'all' ? filters.status : undefined,
        include_all: !filters.course_id && filters.status === 'all'
      });

      // Close modal and start polling
      setCustomEmailModalOpen(false);
      setCustomEmailTaskId(result.task_id);
      setCustomEmailProgress({ processed: 0, total: result.total_applications });
      
      // Start polling for status
      pollCustomEmailTask(result.task_id);
      
    } catch (err: any) {
      setActionError(`❌ Failed to start custom email task\n${err.response?.data?.error || err.message}`);
      setCustomEmailLoading(false);
    }
  };

  // Poll for custom email task status
  const pollCustomEmailTask = async (taskId: string) => {
    try {
      console.log('🔄 Polling custom email task:', taskId);
      const status = await applicationService.getCustomEmailTaskStatus(taskId);
      console.log('📊 Task status response:', status);
      
      // Update progress
      if (status.progress) {
        setCustomEmailProgress(status.progress);
      }
      
      if (status.status === 'completed') {
        console.log('✅ Task completed, results:', status.results);
        // Task completed successfully
        setCustomEmailLoading(false);
        setCustomEmailTaskId(null);
        setCustomEmailProgress(null);
        
        if (status.results) {
          // Store failed emails for retry functionality
          if (status.results.failed_emails && status.results.failed_emails.length > 0) {
            console.log('❌ Found failed emails:', status.results.failed_emails);
            setFailedEmails(status.results.failed_emails);
          } else {
            console.log('✅ No failed emails');
            setFailedEmails([]);
          }
          
          // Show success message with option to view failures
          const successMessage = `✅ Custom Email Sent!\n\nSent to: ${status.results.sent_count} applicants\nFailed: ${status.results.failed_count}\nTotal applications: ${status.results.total_applications}`;
          
          if (status.results.failed_count > 0) {
            console.log('💬 Showing failure confirmation dialog');
            const showFailures = confirm(`${successMessage}\n\nWould you like to view and retry the failed emails?`);
            if (showFailures) {
              console.log('👀 Opening failed emails modal');
              setShowFailedEmailsModal(true);
            }
          } else {
            alert(successMessage);
            setCustomEmailSubject('');
            setCustomEmailMessage('');
          }
        }
      } else if (status.status === 'failed') {
        console.log('❌ Task failed:', status.error);
        // Task failed
        setCustomEmailLoading(false);
        setCustomEmailTaskId(null);
        setCustomEmailProgress(null);
        setActionError(`❌ Custom email task failed: ${status.error || 'Unknown error'}`);
      } else {
        console.log(`⏳ Task still in progress (${status.status}), continuing to poll...`);
        // Task still in progress, continue polling
        setTimeout(() => pollCustomEmailTask(taskId), 2000); // Poll every 2 seconds
      }
      
    } catch (err: any) {
      console.error('❌ Error polling custom email task:', err);
      // Retry polling after a delay
      setTimeout(() => pollCustomEmailTask(taskId), 3000);
    }
  };

  const handleCohortSelect = (cohortId: string) => {
    setSelectedCohortId(cohortId);
    if (cohortId === 'all') {
      // Show all apps for the selected course
      setFilters(prev => ({
        ...prev,
        course_id: selectedCourseId,
        cohort_label: '',
        application_window_id: '',
        page: 1,
      }));
      return;
    }

    const selected = cohorts.find((c) => c.id === cohortId);
    if (!selected) return;

    const isUnassigned = cohortId.startsWith('unassigned-');
    setFilters(prev => ({
      ...prev,
      course_id: selected.courseId ? selected.courseId.toString() : '',
      application_window_id: isUnassigned ? 'none' : (selected.applicationWindowId ? selected.applicationWindowId.toString() : ''),
      cohort_label: !isUnassigned && !selected.applicationWindowId && selected.label ? selected.label : '',
      page: 1,
    }));
  };

  const handleCourseSelect = (courseId: string) => {
    setSelectedCourseId(courseId);
    setSelectedCohortId('all');
    setCourseSelected(true);
    setFilters(prev => ({
      ...prev,
      course_id: courseId,
      cohort_label: '',
      application_window_id: '',
      page: 1,
    }));
  };

  const handleBackToCourses = () => {
    setSelectedCourseId('');
    setSelectedCohortId('all');
    setCourseSelected(false);
    setApplications([]);
    setStatistics(null);
    setFilters(prev => ({
      ...prev,
      course_id: '',
      cohort_label: '',
      application_window_id: '',
      page: 1,
    }));
  };

  // Filter cohorts to show only for the selected course
  const displayedCohorts = cohorts.filter(c => c.courseId?.toString() === selectedCourseId);
  console.log('[DEBUG-ADMIN] selectedCourseId:', selectedCourseId, 'courseSelected:', courseSelected, 'cohorts:', cohorts.length, 'displayedCohorts:', displayedCohorts.length);
  const selectedCourse = courses.find(c => c.id.toString() === selectedCourseId);

  const formatShortDate = (value?: string | null) => {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  };

  const handleRetryFailedEmails = async () => {
    if (failedEmails.length === 0) {
      setActionError('No failed emails to retry');
      return;
    }

    setRetryEmailsLoading(true);
    setActionError(null);
    
    try {
      // Start background retry task
      const result = await applicationService.retryFailedEmails({
        failed_emails: failedEmails,
        subject: customEmailSubject.trim(),
        message: customEmailMessage.trim()
      });

      // Start polling for retry task status
      pollRetryTask(result.task_id);
      
    } catch (err: any) {
      setActionError(`❌ Failed to start email retry\n${err.response?.data?.error || err.message}`);
      setRetryEmailsLoading(false);
    }
  };

  // Poll for retry task status
  const pollRetryTask = async (taskId: string) => {
    try {
      const status = await applicationService.getCustomEmailTaskStatus(taskId);
      
      if (status.status === 'completed') {
        // Task completed successfully
        setRetryEmailsLoading(false);
        
        if (status.results) {
          // Update failed emails list with still failed ones
          setFailedEmails(status.results.still_failed || []);
          
          // Show retry results
          alert(`✅ Email Retry Completed!\n\nNewly successful: ${status.results.sent_count}\nStill failed: ${status.results.failed_count}\nTotal retried: ${status.results.total_retried}`);
          
          // Close modal if no more failures
          if (status.results.failed_count === 0) {
            setShowFailedEmailsModal(false);
            setCustomEmailSubject('');
            setCustomEmailMessage('');
          }
        }
      } else if (status.status === 'failed') {
        // Task failed
        setRetryEmailsLoading(false);
        setActionError(`❌ Email retry failed: ${status.error || 'Unknown error'}`);
      } else {
        // Task still in progress, continue polling
        setTimeout(() => pollRetryTask(taskId), 2000);
      }
      
    } catch (err: any) {
      console.error('Error polling retry task:', err);
      // Retry polling after a delay
      setTimeout(() => pollRetryTask(taskId), 3000);
    }
  };

  const toggleSelectApplication = (appId: number) => {
    setSelectedApplicationIds(prev =>
      prev.includes(appId) ? prev.filter(id => id !== appId) : [...prev, appId]
    );
  };

  const toggleSelectAll = () => {
    if (selectedApplicationIds.length === applications.length) {
      setSelectedApplicationIds([]);
    } else {
      setSelectedApplicationIds(applications.map(app => app.id));
    }
  };

  const handleBulkActionClick = (action: 'approve' | 'reject' | 'waitlist') => {
    if (selectedApplicationIds.length === 0) {
      setError('Please select at least one application');
      return;
    }
    setBulkAction(action);
    setBulkActionModalOpen(true);
  };

  const executeBulkAction = async () => {
    if (!bulkAction) return;
    
    if (bulkAction === 'reject' && !bulkRejectionReason.trim()) {
      setActionError('Please provide a reason for rejection');
      return;
    }
    
    setActionLoading(true);
    setActionError(null);
    setTaskInProgress(true);
    setTaskProgress({ processed: 0, total: selectedApplicationIds.length });
    setTaskResults(null);
    
    try {
      // Start the background task
      const response = await applicationService.bulkAction({
        action: bulkAction,
        application_ids: selectedApplicationIds,
        rejection_reason: bulkAction === 'reject' ? bulkRejectionReason : undefined,
        custom_message: bulkAction === 'approve' ? bulkCustomMessage : undefined,
        send_emails: true,
      });
      
      setTaskId(response.task_id);
      setBulkActionModalOpen(false);
      
      // Start polling for task status
      const pollInterval = response.poll_interval_seconds || 2;
      const pollTaskStatus = async () => {
        try {
          const status = await applicationService.getBulkActionStatus(response.task_id);
          
          // Update progress
          setTaskProgress({
            processed: status.progress.processed,
            total: status.progress.total
          });
          
          if (status.status === 'completed') {
            // Task completed successfully
            setTaskInProgress(false);
            setTaskResults(status.results);
            setActionLoading(false);
            
            // Reload data
            await loadApplications();
            await loadStatistics();
            
            // Show success message with results
            let resultsMessage = `✅ Bulk ${status.action.toUpperCase()} completed successfully!\n\n`;
            if (status.summary) {
              resultsMessage += `📊 Summary:\n`;
              resultsMessage += `   Total Processed: ${status.summary.total_processed}\n`;
              resultsMessage += `   ✅ Successful: ${status.summary.successful}\n`;
              resultsMessage += `   ❌ Failed: ${status.summary.failed}\n`;
            }
            
            if (status.results?.failed && status.results.failed.length > 0) {
              resultsMessage += `\n❌ Failed Applications:\n`;
              status.results.failed.slice(0, 5).forEach((fail: any) => {
                resultsMessage += `   - ID ${fail.id}: ${fail.error}\n`;
              });
              if (status.results.failed.length > 5) {
                resultsMessage += `   ... and ${status.results.failed.length - 5} more\n`;
              }
            }
            
            alert(resultsMessage);
            
            // Reset state
            setSelectedApplicationIds([]);
            setBulkRejectionReason('');
            setBulkCustomMessage('');
            setBulkAction(null);
            setTaskId(null);
            setTaskResults(null);
            
          } else if (status.status === 'failed') {
            // Task failed
            setTaskInProgress(false);
            setActionLoading(false);
            setActionError(`❌ Bulk action failed: ${status.error || 'Unknown error'}`);
            setTaskId(null);
            
          } else {
            // Still processing, continue polling
            setTimeout(pollTaskStatus, pollInterval * 1000);
          }
        } catch (err: any) {
          console.error('Error polling task status:', err);
          setTaskInProgress(false);
          setActionLoading(false);
          setActionError(`❌ Failed to check task status: ${err.message}`);
          setTaskId(null);
        }
      };
      
      // Start polling after a brief delay
      setTimeout(pollTaskStatus, pollInterval * 1000);
      
    } catch (err: any) {
      const errorMsg = err.response?.data?.details || err.message || `Failed to start bulk ${bulkAction}`;
      setActionError(`❌ Failed to start bulk action\n\n${errorMsg}`);
      setActionLoading(false);
      setTaskInProgress(false);
      setTaskId(null);
    }
  };

  const handleChangeStatus = async () => {
    if (!selectedApplication || !newStatus) return;
    
    setActionLoading(true);
    setActionError(null);
    
    try {
      await applicationService.changeStatus(selectedApplication.id, {
        status: newStatus as 'pending' | 'approved' | 'rejected' | 'waitlisted' | 'withdrawn',
        reason: statusChangeReason || undefined
      });
      
      await loadApplications();
      await loadStatistics();
      
      setStatusChangeModalOpen(false);
      setNewStatus('');
      setStatusChangeReason('');
      setSelectedApplication(null);
      
      alert(`✅ Status changed successfully to ${newStatus}.${newStatus === 'approved' ? ' The account/enrollment workflow and approval email were processed.' : ''}`);
    } catch (err: any) {
      setActionError(`❌ Failed to change status\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleResendApprovalEmail = async () => {
    if (!selectedApplication) return;
    
    setActionLoading(true);
    setActionError(null);
    
    try {
      const result = await applicationService.resendApprovalEmail(
        selectedApplication.id,
        {
          custom_message: resendCustomMessage,
          include_credentials: resendWithCredentials
        }
      );
      
      let message = `✅ Approval email resent successfully!\n\nUsername: ${result.username}`;
      if (result.credentials_reset) {
        message += '\n⚠️ New password has been generated and sent via email.';
      }
      
      alert(message);
      setResendEmailModalOpen(false);
      setResendWithCredentials(false);
      setResendCustomMessage('');
    } catch (err: any) {
      setActionError(`❌ Failed to resend email\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handlePromoteFromWaitlist = async (applicationId: number) => {
    if (!confirm('Promote this application from waitlist to pending review?')) return;
    
    setActionLoading(true);
    setActionError(null);
    
    try {
      await applicationService.promoteFromWaitlist(applicationId);
      await loadApplications();
      await loadStatistics();
      setDetailModalOpen(false);
      
      alert('✅ Application promoted to pending review. Notification email sent.');
    } catch (err: any) {
      setActionError(`❌ Failed to promote application\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleOpenMigrateModal = async (application: CourseApplication) => {
    setSelectedApplication(application);
    setMigrateNotes('');
    setMigrateSendEmail(true);
    setNextCohortInfo(null);
    setMigrateModalOpen(true);
    
    // Auto-detect next cohort
    setLoadingNextCohort(true);
    try {
      const res = await waitlistService.getNextCohort(
        application.course_id,
        application.application_window_id ?? undefined
      );
      setNextCohortInfo(res.data);
    } catch {
      setNextCohortInfo(null);
    } finally {
      setLoadingNextCohort(false);
    }
  };

  const handleMigrateToNextCohort = async () => {
    if (!selectedApplication || !nextCohortInfo) return;
    setActionLoading(true);
    setActionError(null);
    try {
      await waitlistService.migrateApplication(selectedApplication.id, {
        target_window_id: nextCohortInfo.window_id,
        notes: migrateNotes || undefined,
        send_email: migrateSendEmail,
      });
      await loadApplications();
      await loadStatistics();
      setMigrateModalOpen(false);
      setDetailModalOpen(false);
      setSelectedApplication(null);
      alert(`✅ Application migrated to ${nextCohortInfo.cohort_label || 'next cohort'} successfully!${nextCohortInfo.requires_payment ? ' (Payment required for new cohort)' : ''}`);
    } catch (err: any) {
      setActionError(`❌ Migration failed: ${err.response?.data?.error || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleBulkMigrateWaitlist = async (courseId: number) => {
    if (!confirm('Migrate all waitlisted applications for this course to the next available cohort?')) return;
    setActionLoading(true);
    setActionError(null);
    try {
      const res = await waitlistService.bulkMigrateWaitlist({
        course_id: courseId,
        send_emails: true,
      });
      await loadApplications();
      await loadStatistics();
      alert(`✅ Migrated ${res.data.migrated_count} application(s) to ${res.data.target_cohort_label}. Failed: ${res.data.failed_count}`);
    } catch (err: any) {
      setActionError(`❌ Bulk migration failed: ${err.response?.data?.error || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleSendWaitlistUpdate = async () => {
    if (!selectedApplication || !waitlistUpdateMessage.trim()) {
      setActionError('⚠️ Please enter an update message');
      return;
    }
    
    setActionLoading(true);
    setActionError(null);
    
    try {
      await applicationService.sendWaitlistUpdate(
        selectedApplication.id,
        waitlistUpdateMessage
      );
      
      alert('✅ Waitlist update sent successfully!');
      setWaitlistModalOpen(false);
      setWaitlistUpdateMessage('');
      await loadApplications();
    } catch (err: any) {
      setActionError(`❌ Failed to send update\n${err.response?.data?.details || err.message}`);
    } finally {
      setActionLoading(false);
    }
  };

  const getStatusBadge = (status: string) => {
    const statusConfig: Record<string, { variant: any; icon: any; label: string }> = {
      pending: { variant: 'default', icon: Clock, label: 'Pending Review' },
      approved: { variant: 'success', icon: CheckCircle, label: 'Approved' },
      rejected: { variant: 'destructive', icon: XCircle, label: 'Rejected' },
      waitlisted: { variant: 'secondary', icon: Pause, label: 'Waitlisted' },
    };
    
    const config = statusConfig[status] || statusConfig.pending;
    const Icon = config.icon;
    
    return (
      <Badge variant={config.variant} className="flex items-center gap-1">
        <Icon className="w-3 h-3" />
        {config.label}
      </Badge>
    );
  };

  const getScoreBadge = (score: number | null | undefined, label: string) => {
    if (score === null || score === undefined) return null;
    
    let colorClass = 'bg-gray-100 text-gray-800';
    if (score >= 80) colorClass = 'bg-green-100 text-green-800';
    else if (score >= 60) colorClass = 'bg-blue-100 text-blue-800';
    else if (score >= 40) colorClass = 'bg-yellow-100 text-yellow-800';
    else colorClass = 'bg-red-100 text-red-800';
    
    return (
      <div className={`px-2 py-1 rounded text-xs font-medium ${colorClass}`}>
        {label}: {score}
      </div>
    );
  };

  const selectedCohort = cohorts.find(c => c.id === selectedCohortId);

  // ── Step 1: Select a course (when no course selected and multiple courses exist)
  if (!courseSelected && courses.length > 1) {
    return (
      <div className="space-y-6">
        <div>
          <h2 className="text-xl font-bold text-gray-900 flex items-center gap-2">
            <GraduationCap className="w-6 h-6 text-brand-accent" />
            Select a Course
          </h2>
          <p className="text-gray-500 mt-1">Choose a course to view and manage its applications by cohort.</p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {courses.map(course => {
            const windowCount = course.application_windows?.length || 0;
            return (
              <button
                key={course.id}
                onClick={() => handleCourseSelect(course.id.toString())}
                className="text-left p-5 rounded-xl border-2 border-gray-200 bg-white hover:border-brand-accent hover:shadow-lg transition-all group"
              >
                <div className="flex items-start justify-between mb-3">
                  <GraduationCap className="w-8 h-8 text-brand-accent group-hover:text-brand-accent/80" />
                  <span className="text-2xl font-bold text-brand-accent">{course.applications_count}</span>
                </div>
                <h3 className="font-semibold text-gray-900 text-base mb-1 line-clamp-2">{course.title}</h3>
                <div className="flex items-center gap-2 mt-3 text-xs text-gray-500">
                  <Layers className="w-3.5 h-3.5" />
                  <span>{windowCount} cohort{windowCount !== 1 ? 's' : ''}</span>
                  <span className="text-gray-300">•</span>
                  <Users className="w-3.5 h-3.5" />
                  <span>{course.applications_count} application{course.applications_count !== 1 ? 's' : ''}</span>
                </div>
              </button>
            );
          })}
        </div>
      </div>
    );
  }

  if (!courseSelected && courses.length === 0) {
    return (
      <div className="text-center py-16">
        <GraduationCap className="w-16 h-16 mx-auto text-gray-300" />
        <h3 className="text-lg font-semibold text-gray-700 mt-4">No Courses Found</h3>
        <p className="text-gray-500 mt-1">No courses with applications found yet.</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Back to courses button (multi-course) */}
      {courses.length > 1 && (
        <div className="flex items-center gap-3">
          <Button variant="ghost" size="sm" onClick={handleBackToCourses} className="text-gray-500 hover:text-gray-700">
            ← Back to courses
          </Button>
          <div className="h-5 w-px bg-gray-300" />
          <GraduationCap className="w-5 h-5 text-brand-accent" />
          <span className="font-semibold text-gray-900">{selectedCourse?.title}</span>
          <Badge variant="outline" className="text-brand-accent border-brand/20">{selectedCourse?.applications_count} apps</Badge>
        </div>
      )}

      {/* Background Task Progress Indicator */}
      {taskInProgress && (
        <Card className="border-brand-accent/30 bg-brand/5">
          <CardContent className="pt-6">
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <RefreshCw className="w-5 h-5 text-brand-accent animate-spin" />
                  <div>
                    <h3 className="font-semibold text-brand">
                      Processing Bulk {bulkAction?.toUpperCase()}...
                    </h3>
                    <p className="text-sm text-brand-accent">
                      {taskProgress.processed} of {taskProgress.total} applications processed
                    </p>
                  </div>
                </div>
                <div className="text-right">
                  <p className="text-2xl font-bold text-brand">
                    {taskProgress.total > 0 
                      ? Math.round((taskProgress.processed / taskProgress.total) * 100)
                      : 0}%
                  </p>
                  <p className="text-xs text-brand-accent">Complete</p>
                </div>
              </div>
              
              {/* Progress Bar */}
              <div className="w-full bg-brand/10 rounded-full h-3 overflow-hidden">
                <div 
                  className="bg-brand-accent h-full rounded-full transition-all duration-500 ease-out"
                  style={{ 
                    width: `${taskProgress.total > 0 
                      ? (taskProgress.processed / taskProgress.total) * 100 
                      : 0}%` 
                  }}
                />
              </div>
              
              <Alert className="border-brand/20 bg-white">
                <AlertCircle className="h-4 w-4 text-brand-accent" />
                <AlertDescription className="text-brand">
                  Please wait while we process your bulk action. This may take a few moments.
                  You can continue working on other tasks, and we'll notify you when it's complete.
                </AlertDescription>
              </Alert>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Statistics Cards */}
      {statistics && (
        <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
          <Card>
            <CardContent className="pt-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-gray-600">Total Applications</p>
                  <p className="text-3xl font-bold">{statistics.total_applications}</p>
                </div>
                <Users className="w-10 h-10 text-brand-accent" />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="pt-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-gray-600">Pending Review</p>
                  <p className="text-3xl font-bold text-yellow-600">{statistics.status_breakdown.pending}</p>
                </div>
                <Clock className="w-10 h-10 text-yellow-500" />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="pt-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-gray-600">Approved</p>
                  <p className="text-3xl font-bold text-green-600">{statistics.status_breakdown.approved}</p>
                </div>
                <CheckCircle className="w-10 h-10 text-green-500" />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="pt-6">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-gray-600">Avg Score</p>
                  <p className="text-3xl font-bold text-blue-600">
                    {typeof statistics.average_scores?.application_score === 'number' 
                      ? statistics.average_scores.application_score.toFixed(1) 
                      : 'N/A'}
                  </p>
                </div>
                <TrendingUp className="w-10 h-10 text-brand-accent" />
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* Filters and Actions */}
      <Card>
        <CardHeader>
          <div className="flex justify-between items-center">
            <div>
              <CardTitle>
                {selectedCohort 
                  ? `${selectedCohort.label} — Applications` 
                  : selectedCourse 
                    ? `${selectedCourse.title} — Applications`
                    : 'Course Applications'}
              </CardTitle>
              <CardDescription>
                {selectedCohort
                  ? `Showing applications for ${selectedCohort.label} in ${selectedCourse?.title || 'selected course'}`
                  : selectedCourse
                    ? `Review and manage applications for ${selectedCourse.title}`
                    : 'Review and manage all course applications'
                }
              </CardDescription>
            </div>
            <div className="flex gap-2">
              <Button 
                onClick={() => setCustomEmailModalOpen(true)} 
                variant="outline" 
                className="bg-green-50 hover:bg-green-100 border-green-200 text-green-700"
                disabled={customEmailLoading}
              >
                <Send className="w-4 h-4 mr-2" />
                {customEmailLoading ? 'Sending...' : 'Send Custom Email'}
              </Button>
              <Button onClick={handleExport} variant="outline">
                <Download className="w-4 h-4 mr-2" />
                Export CSV
              </Button>
              {/* Debug button for testing failed emails modal */}
              <Button 
                onClick={() => {
                  setFailedEmails([
                    { email: 'test1@example.com', recipient_name: 'Test User 1', error: 'SMTP timeout' },
                    { email: 'test2@example.com', recipient_name: 'Test User 2', error: 'Invalid email address' }
                  ]);
                  setShowFailedEmailsModal(true);
                }} 
                variant="outline"
                className="bg-red-50 hover:bg-red-100 border-red-200 text-red-700"
              >
                🐛 Test Failed Emails
              </Button>
            </div>
          </div>
          
          {/* Custom Email Progress */}
          {customEmailProgress && customEmailTaskId && (
            <div className="bg-blue-50 border border-blue-200 rounded-lg p-4 mb-4">
              <div className="flex items-center justify-between mb-2">
                <div className="flex items-center space-x-2">
                  <div className="w-4 h-4 border-2 border-blue-600 border-t-transparent rounded-full animate-spin"></div>
                  <span className="text-blue-800 font-medium">Sending custom emails...</span>
                </div>
                <span className="text-blue-600 text-sm">
                  {customEmailProgress.processed}/{customEmailProgress.total} processed
                </span>
              </div>
              <div className="w-full bg-blue-200 rounded-full h-2">
                <div 
                  className="bg-blue-600 h-2 rounded-full transition-all duration-300"
                  style={{ 
                    width: `${Math.round((customEmailProgress.processed / customEmailProgress.total) * 100)}%` 
                  }}
                ></div>
              </div>
              <div className="text-xs text-blue-700 mt-1">
                Progress: {Math.round((customEmailProgress.processed / customEmailProgress.total) * 100)}%
              </div>
            </div>
          )}
        </CardHeader>
        <CardContent>
          {/* Cohort Switcher */}            <div className="mb-6 rounded-lg border border-brand/10 bg-gradient-to-r from-brand/5 to-brand-accent/5 p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2">
                <Layers className="w-5 h-5 text-brand-accent" />
                <span className="text-base font-semibold text-brand">
                  Cohorts{selectedCourse ? ` — ${selectedCourse.title}` : ''}
                </span>
                {selectedCohort && (
                  <Badge variant="outline" className="ml-2 text-brand-accent border-brand/20">
                    {selectedCohort.label}
                  </Badge>
                )}
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => handleCohortSelect('all')}
                className={selectedCohortId === 'all' ? 'bg-brand/10' : ''}
              >
                All ({displayedCohorts.reduce((s, c) => s + (c.applicationsCount || 0), 0)})
              </Button>
            </div>

            {displayedCohorts.length === 0 ? (
              <p className="text-sm text-gray-500">No cohorts detected yet.</p>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {displayedCohorts.map(cohort => (
                  <button
                    key={cohort.id}
                    onClick={() => handleCohortSelect(cohort.id)}
                    className={`text-left p-3 rounded-lg border transition-all ${
                      selectedCohortId === cohort.id
                        ? 'border-brand-accent bg-brand text-white shadow-md'
                        : 'border-gray-200 bg-white hover:border-brand-accent/50 hover:shadow-sm'
                    }`}
                  >
                    <div className="flex items-center justify-between mb-1">
                      <span className={`text-sm font-semibold truncate ${
                        selectedCohortId === cohort.id ? 'text-white' : 'text-gray-900'
                      }`}>
                        {cohort.label}
                      </span>
                      <Badge
                        variant="outline"
                        className={selectedCohortId === cohort.id
                          ? 'bg-white/20 text-white border-white/40 text-xs'
                          : `${getCohortBadgeStyles(cohort.status)} text-xs`
                        }
                      >
                        {cohort.status}
                      </Badge>
                    </div>
                    {cohort.courseTitle && courses.length > 1 && (
                      <p className={`text-xs truncate mb-1 ${                          selectedCohortId === cohort.id ? 'text-white/70' : 'text-gray-500'
                      }`}>
                        {cohort.courseTitle}
                      </p>
                    )}
                    <div className="flex items-center justify-between">
                      <span className={`text-xs ${                          selectedCohortId === cohort.id ? 'text-white/70' : 'text-gray-500'
                      }`}>
                        {cohort.opensAt && (
                          <>
                            <CalendarDays className="w-3 h-3 inline mr-1" />
                            {formatShortDate(cohort.opensAt)}
                          </>
                        )}
                      </span>
                      <span className={`text-sm font-bold ${
                        selectedCohortId === cohort.id ? 'text-white' : 'text-brand-accent'
                      }`}>
                        {cohort.applicationsCount ?? 0} <span className="text-xs font-normal">apps</span>
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="flex flex-wrap gap-4 mb-6">
            <div className="flex-1 min-w-[200px]">
              <div className="relative">
                <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 text-gray-400 w-4 h-4" />
                <Input
                  placeholder="Search by name or email..."
                  value={searchInput}
                  onChange={handleSearchChange}
                  className="pl-10"
                />
                {searchInput && searchInput !== filters.search && (
                  <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                    <div className="w-3 h-3 border-2 border-gray-400 border-t-transparent rounded-full animate-spin" />
                  </div>
                )}
              </div>
            </div>

            <Select
              value={filters.status}
              onValueChange={(value) => setFilters({ ...filters, status: value, page: 1 })}
            >
              <SelectTrigger className="w-[180px]">
                <SelectValue placeholder="Filter by status" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All Status</SelectItem>
                <SelectItem value="pending">Pending</SelectItem>
                <SelectItem value="approved">Approved</SelectItem>
                <SelectItem value="rejected">Rejected</SelectItem>
                <SelectItem value="waitlisted">Waitlisted</SelectItem>
              </SelectContent>
            </Select>

            <Select
              value={filters.sort_by}
              onValueChange={(value) => setFilters({ ...filters, sort_by: value, page: 1 })}
            >
              <SelectTrigger className="w-[180px]">
                <SelectValue placeholder="Sort by" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="submission_date">Submission Date</SelectItem>
                <SelectItem value="final_rank">Final Rank</SelectItem>
                <SelectItem value="application_score">Application Score</SelectItem>
                <SelectItem value="readiness_score">Readiness Score</SelectItem>
                <SelectItem value="risk_score">Risk Score</SelectItem>
              </SelectContent>
            </Select>
          </div>

          {/* Advanced Filters */}
          <div className="mb-6">
            <AdvancedFilters 
              onFiltersChange={handleAdvancedFiltersChange}
              initialFilters={{
                country: filters.country,
                city: filters.city,
                education_level: filters.education_level,
                current_status: filters.current_status,
                excel_skill_level: filters.excel_skill_level,
                referral_source: filters.referral_source,
                date_from: filters.date_from,
                date_to: filters.date_to,
                min_score: filters.min_score,
                max_score: filters.max_score,
                score_type: filters.score_type,
              }}
            />
          </div>

          {error && (
            <Alert variant="destructive" className="mb-4">
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}

          {/* Bulk Actions Bar */}
          {selectedApplicationIds.length > 0 && (
            <div className="bg-brand/5 border border-brand/20 rounded-lg p-4 mb-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <CheckCircle className="w-5 h-5 text-brand-accent" />
                  <span className="font-medium text-brand">
                    {selectedApplicationIds.length} application(s) selected
                  </span>
                </div>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="default"
                    onClick={() => handleBulkActionClick('approve')}
                    disabled={actionLoading}
                  >
                    <ThumbsUp className="w-4 h-4 mr-1" />
                    Bulk Approve
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => handleBulkActionClick('waitlist')}
                    disabled={actionLoading}
                  >
                    <Pause className="w-4 h-4 mr-1" />
                    Bulk Waitlist
                  </Button>
                  {selectedCourseId && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleBulkMigrateWaitlist(parseInt(selectedCourseId))}
                      disabled={actionLoading}
                      className="border-brand/20 text-brand-accent hover:bg-brand/5"
                    >
                      <ArrowRightLeft className="w-4 h-4 mr-1" />
                      Migrate Waitlist
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="destructive"
                    onClick={() => handleBulkActionClick('reject')}
                    disabled={actionLoading}
                  >
                    <ThumbsDown className="w-4 h-4 mr-1" />
                    Bulk Reject
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setSelectedApplicationIds([])}
                  >
                    Clear
                  </Button>
                </div>
              </div>
            </div>
          )}

          {loading ? (
            <div className="text-center py-12">
              <RefreshCw className="w-8 h-8 animate-spin mx-auto text-gray-400" />
              <p className="text-gray-500 mt-2">Loading applications...</p>
            </div>
          ) : applications.length === 0 ? (
            <div className="text-center py-12">
              <FileText className="w-12 h-12 mx-auto text-gray-400" />
              <p className="text-gray-500 mt-2">No applications found</p>
            </div>
          ) : (
            <div className="space-y-3">
              {/* Select All Checkbox */}
              {applications.length > 0 && (
                <div className="flex items-center gap-2 p-3 bg-gray-50 rounded-lg">
                  <input
                    type="checkbox"
                    checked={selectedApplicationIds.length === applications.length}
                    onChange={toggleSelectAll}
                    className="w-4 h-4 rounded border-gray-300"
                  />
                  <span className="text-sm font-medium text-gray-700">
                    Select All ({applications.length})
                  </span>
                </div>
              )}
              
              {applications.map((application) => (
                <div
                  key={application.id}
                  className="border rounded-lg p-4 hover:shadow-md transition-shadow"
                >
                  <div className="flex items-start gap-3">
                    {/* Selection Checkbox */}
                    <input
                      type="checkbox"
                      checked={selectedApplicationIds.includes(application.id)}
                      onChange={() => toggleSelectApplication(application.id)}
                      className="mt-1 w-4 h-4 rounded border-gray-300"
                      onClick={(e) => e.stopPropagation()}
                    />
                    
                    <div className="flex-1">
                      <div className="flex items-center gap-3 mb-2 flex-wrap">
                        <h3 className="font-semibold text-lg">{application.full_name}</h3>
                        {getStatusBadge(application.status)}
                        {application.cohort_label && (
                          <Badge variant="outline" className="bg-brand-accent/10 text-brand-accent border-brand-accent/20 text-xs">
                            {application.cohort_label}
                          </Badge>
                        )}
                      </div>
                      
                      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm text-gray-600 mb-3">
                        <div>
                          <span className="font-medium">Email:</span> {application.email}
                        </div>
                        <div>
                          <span className="font-medium">Phone:</span> {application.phone}
                        </div>
                        <div>
                          <span className="font-medium">{getSkillProfileLabel(application.skill_profile_key)}:</span>{' '}
                          {application.tool_skill_level || application.excel_skill_level?.replace('_', ' ')}
                        </div>
                        <div>
                          <span className="font-medium">Location:</span>{' '}
                          {application.city}, {application.country}
                        </div>
                      </div>

                      {/* Payment Info Row */}
                      {(application.amount_paid != null || application.cohort_effective_price != null || application.payment_status) && (
                        <div className="flex flex-wrap items-center gap-2 mb-2 text-xs">
                          {/* Payment amount */}
                          {application.cohort_effective_price != null && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 border border-indigo-200 text-indigo-700 font-medium">
                              💳 {application.course_currency || 'USD'} {application.cohort_effective_price.toLocaleString()}
                            </span>
                          )}
                          {/* Scholarship badge */}
                          {application.cohort_scholarship_type === 'full' && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-green-50 border border-green-200 text-green-700 font-medium">
                              🎓 Full Scholarship
                            </span>
                          )}
                          {application.cohort_scholarship_type === 'partial' && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-700 font-medium">
                              🎓 {application.cohort_scholarship_percentage || 0}% Scholarship
                            </span>
                          )}
                          {/* Payment status */}
                          {application.payment_status && (
                            <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-medium ${
                              application.payment_status === 'completed' || application.payment_status === 'confirmed'
                                ? 'bg-green-50 text-green-700 border border-green-200'
                                : application.payment_status === 'pending_bank_transfer'
                                ? 'bg-blue-50 text-blue-700 border border-blue-200'
                                : application.payment_status === 'failed'
                                ? 'bg-red-50 text-red-700 border border-red-200'
                                : 'bg-yellow-50 text-yellow-700 border border-yellow-200'
                            }`}>
                              {application.payment_status === 'pending_bank_transfer' ? '🏦 Awaiting Transfer' :
                               application.payment_status === 'completed' ? '✅ Paid' :
                               application.payment_status === 'confirmed' ? '✅ Confirmed' :
                               application.payment_status === 'failed' ? '❌ Failed' :
                               '⏳ ' + application.payment_status}
                            </span>
                          )}
                          {/* Payment method */}
                          {application.payment_method && (
                            <span className="text-gray-400">
                              via {application.payment_method.replace('_', ' ')}
                            </span>
                          )}
                          {/* Original price with strikethrough for partial scholarship */}
                          {application.cohort_scholarship_type === 'partial' && application.cohort_original_price && application.cohort_effective_price && (
                            <span className="text-gray-400 line-through">
                              {application.course_currency || 'USD'} {application.cohort_original_price.toLocaleString()}
                            </span>
                          )}
                        </div>
                      )}

                      <div className="flex flex-wrap gap-2 mb-3">
                        {getScoreBadge(application.final_rank, 'Final Rank')}
                        {getScoreBadge(application.application_score, 'App')}
                        {getScoreBadge(application.readiness_score, 'Readiness')}
                        {getScoreBadge(application.commitment_score, 'Commitment')}
                        {getScoreBadge(application.risk_score, 'Risk')}
                      </div>

                      <p className="text-xs text-gray-500">
                        Submitted: {new Date(application.submission_date).toLocaleString()}
                      </p>
                    </div>

                    <div className="flex flex-col gap-2 ml-4">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => handleViewDetails(application)}
                      >
                        <Eye className="w-4 h-4 mr-1" />
                        View Details
                      </Button>
                      
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          setSelectedApplication(application);
                          setNewStatus(application.status);
                          setStatusChangeModalOpen(true);
                        }}
                        disabled={actionLoading}
                      >
                        <RefreshCw className="w-4 h-4 mr-1" />
                        Change Status
                      </Button>
                      
                      {application.status === 'pending' && (
                        <>
                          {/* Bank Transfer confirm button */}
                          {application.payment_method === 'bank_transfer' && application.payment_status === 'pending_bank_transfer' && (
                            <Button
                              size="sm"
                              variant="outline"
                              className="border-emerald-500 text-emerald-700 hover:bg-emerald-50"
                              onClick={() => handleConfirmBankTransfer(application.id)}
                              disabled={actionLoading}
                            >
                              ✓ Confirm Bank Transfer
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="default"
                            onClick={() => handleApprove(application.id)}
                            disabled={actionLoading}
                          >
                            <ThumbsUp className="w-4 h-4 mr-1" />
                            Approve
                          </Button>
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                              setSelectedApplication(application);
                              setDetailModalOpen(true);
                            }}
                            disabled={actionLoading}
                          >
                            <Pause className="w-4 h-4 mr-1" />
                            Waitlist
                          </Button>
                        </>
                      )}
                      
                      {application.status === 'approved' && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setSelectedApplication(application);
                            setResendEmailModalOpen(true);
                          }}
                          disabled={actionLoading}
                        >
                          <RefreshCw className="w-4 h-4 mr-1" />
                          Resend Email
                        </Button>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Pagination */}
          {applications.length > 0 && (
            <div className="flex justify-center gap-2 mt-6">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFilters({ ...filters, page: Math.max(1, filters.page - 1) })}
                disabled={filters.page === 1}
              >
                Previous
              </Button>
              <span className="px-4 py-2 text-sm">Page {filters.page}</span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFilters({ ...filters, page: filters.page + 1 })}
                disabled={applications.length < filters.per_page}
              >
                Next
              </Button>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Detail Modal */}
      <Dialog open={detailModalOpen} onOpenChange={setDetailModalOpen}>
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          {selectedApplication && (
            <>
              <DialogHeader>
                <DialogTitle className="flex items-center gap-2">
                  Application Details
                  {selectedApplication.cohort_label && (
                    <Badge variant="outline" className="text-sm bg-brand-accent/10 text-brand-accent border-brand-accent/20">
                      {selectedApplication.cohort_label}
                    </Badge>
                  )}
                </DialogTitle>
                <DialogDescription>
                  {selectedApplication.full_name} — {selectedApplication.email}
                </DialogDescription>
              </DialogHeader>

              {actionError && (
                <Alert variant="destructive">
                  <AlertCircle className="h-4 w-4" />
                  <AlertDescription>{actionError}</AlertDescription>
                </Alert>
              )}

              <Tabs defaultValue="details" className="w-full">
                <TabsList className="grid w-full grid-cols-3">
                  <TabsTrigger value="details">Details</TabsTrigger>
                  <TabsTrigger value="motivation">Motivation</TabsTrigger>
                  <TabsTrigger value="actions">Actions</TabsTrigger>
                </TabsList>

                <TabsContent value="details" className="space-y-4">
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <Label>Full Name</Label>
                      <p className="font-medium">{selectedApplication.full_name}</p>
                    </div>
                    <div>
                      <Label>Email</Label>
                      <p className="font-medium">{selectedApplication.email}</p>
                    </div>
                    <div>
                      <Label>Phone</Label>
                      <p className="font-medium">{selectedApplication.phone}</p>
                    </div>
                    <div>
                      <Label>WhatsApp</Label>
                      <p className="font-medium">{selectedApplication.whatsapp_number || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>Gender</Label>
                      <p className="font-medium">{selectedApplication.gender || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>Age Range</Label>
                      <p className="font-medium">{selectedApplication.age_range || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>Country</Label>
                      <p className="font-medium">{selectedApplication.country}</p>
                    </div>
                    <div>
                      <Label>City</Label>
                      <p className="font-medium">{selectedApplication.city}</p>
                    </div>
                    <div>
                      <Label>Education Level</Label>
                      <p className="font-medium">{selectedApplication.education_level || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>Current Status</Label>
                      <p className="font-medium">{selectedApplication.current_status || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>Field of Study</Label>
                      <p className="font-medium">{selectedApplication.field_of_study || 'N/A'}</p>
                    </div>
                    <div>
                      <Label>{getSkillProfileLabel(selectedApplication.skill_profile_key)} Skill Level</Label>
                      <p className="font-medium">{selectedApplication.tool_skill_level || selectedApplication.excel_skill_level}</p>
                    </div>
                    <div>
                      <Label>Has Computer</Label>
                      <p className="font-medium">{selectedApplication.has_computer ? 'Yes' : 'No'}</p>
                    </div>
                    <div>
                      <Label>Internet Access</Label>
                      <p className="font-medium">{selectedApplication.internet_access_type || 'N/A'}</p>
                    </div>
                  </div>

                  {/* Payment Details Section */}
                  {(selectedApplication.amount_paid != null || selectedApplication.cohort_effective_price != null || selectedApplication.payment_status) && (
                    <div className="mt-4 pt-4 border-t">
                      <Label className="text-xs text-gray-500 uppercase tracking-wide font-semibold mb-3 block">
                        💳 Payment Information
                      </Label>
                      <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
                        {/* Effective Price */}
                        {(selectedApplication.amount_paid != null || selectedApplication.cohort_effective_price != null) && (
                          <div className="bg-indigo-50 rounded-lg p-3 border border-indigo-200">
                            <p className="text-xs text-indigo-500 font-semibold uppercase tracking-wide">Amount</p>
                            <p className="text-lg font-bold text-indigo-700">
                              {selectedApplication.course_currency || 'USD'}{' '}
                              {(selectedApplication.cohort_effective_price ?? selectedApplication.amount_paid ?? 0).toLocaleString()}
                            </p>
                          </div>
                        )}
                        {/* Payment Status */}
                        {selectedApplication.payment_status && (
                          <div className="bg-gray-50 rounded-lg p-3 border">
                            <p className="text-xs text-gray-500 font-semibold uppercase tracking-wide">Status</p>
                            <p className={`text-sm font-bold mt-0.5 ${
                              selectedApplication.payment_status === 'completed' || selectedApplication.payment_status === 'confirmed'
                                ? 'text-green-700'
                                : selectedApplication.payment_status === 'failed'
                                ? 'text-red-700'
                                : 'text-yellow-700'
                            }`}>
                              {selectedApplication.payment_status.replace('_', ' ')}
                            </p>
                          </div>
                        )}
                        {/* Payment Method */}
                        {selectedApplication.payment_method && (
                          <div className="bg-gray-50 rounded-lg p-3 border">
                            <p className="text-xs text-gray-500 font-semibold uppercase tracking-wide">Method</p>
                            <p className="text-sm font-bold mt-0.5 capitalize">{selectedApplication.payment_method.replace('_', ' ')}</p>
                          </div>
                        )}
                        {/* Scholarship badge */}
                        {selectedApplication.cohort_scholarship_type && (
                          <div className={`rounded-lg p-3 border ${
                            selectedApplication.cohort_scholarship_type === 'full'
                              ? 'bg-green-50 border-green-200'
                              : 'bg-amber-50 border-amber-200'
                          }`}>
                            <p className="text-xs font-semibold uppercase tracking-wide ${
                              selectedApplication.cohort_scholarship_type === 'full'
                                ? 'text-green-600'
                                : 'text-amber-600'
                            }">Scholarship</p>
                            <p className="text-sm font-bold mt-0.5 ${
                              selectedApplication.cohort_scholarship_type === 'full'
                                ? 'text-green-700'
                                : 'text-amber-700'
                            }">
                              {selectedApplication.cohort_scholarship_type === 'full'
                                ? '🎓 Full Scholarship'
                                : `🎓 ${selectedApplication.cohort_scholarship_percentage || 0}% Covered`}
                            </p>
                          </div>
                        )}
                        {/* Cohort enrollment type */}
                        {(selectedApplication.cohort_enrollment_type || selectedApplication.cohort_label) && (
                          <div className="bg-gray-50 rounded-lg p-3 border">
                            <p className="text-xs text-gray-500 font-semibold uppercase tracking-wide">Cohort</p>
                            <p className="text-sm font-bold mt-0.5">
                              {selectedApplication.cohort_label || '—'}
                              {selectedApplication.cohort_enrollment_type && (
                                <span className="text-gray-500 font-normal ml-1">
                                  ({selectedApplication.cohort_enrollment_type})
                                </span>
                              )}
                            </p>
                          </div>
                        )}
                      </div>
                      {/* Payment reference */}
                      {selectedApplication.payment_reference && (
                        <p className="text-xs text-gray-400 mt-2 font-mono">
                          Ref: {selectedApplication.payment_reference}
                        </p>
                      )}
                    </div>
                  )}

                  <div className="grid grid-cols-4 gap-3 pt-4 border-t">
                    {getScoreBadge(selectedApplication.final_rank, 'Final Rank')}
                    {getScoreBadge(selectedApplication.application_score, 'Application')}
                    {getScoreBadge(selectedApplication.readiness_score, 'Readiness')}
                    {getScoreBadge(selectedApplication.commitment_score, 'Commitment')}
                    {getScoreBadge(selectedApplication.risk_score, 'Risk')}
                  </div>
                </TabsContent>

                <TabsContent value="motivation" className="space-y-4">
                  <div>
                    <Label>Why do you want to join this course?</Label>
                    <p className="text-sm mt-2 whitespace-pre-wrap">{selectedApplication.motivation}</p>
                  </div>
                  <div>
                    <Label>Learning Outcomes</Label>
                    <p className="text-sm mt-2 whitespace-pre-wrap">{selectedApplication.learning_outcomes || 'Not provided'}</p>
                  </div>
                  <div>
                    <Label>Career Impact</Label>
                    <p className="text-sm mt-2 whitespace-pre-wrap">{selectedApplication.career_impact || 'Not provided'}</p>
                  </div>
                  <div>
                    <Label>Referral Source</Label>
                    <p className="text-sm mt-2">{selectedApplication.referral_source || 'Not provided'}</p>
                  </div>
                </TabsContent>

                <TabsContent value="actions" className="space-y-4">
                  <div>
                    <Label htmlFor="notes">Admin Notes</Label>
                    <Textarea
                      id="notes"
                      value={notes}
                      onChange={(e) => setNotes(e.target.value)}
                      rows={4}
                      placeholder="Add internal notes about this application..."
                    />
                    <Button
                      onClick={() => handleUpdateNotes(selectedApplication.id)}
                      disabled={actionLoading}
                      className="mt-2"
                      size="sm"
                    >
                      Save Notes
                    </Button>
                  </div>

                  <div className="flex gap-2 pt-4 border-t">
                    <Button
                      onClick={() => handleRecalculateScores(selectedApplication.id)}
                      disabled={actionLoading}
                      variant="outline"
                      size="sm"
                    >
                      <RefreshCw className="w-4 h-4 mr-2" />
                      Recalculate Scores
                    </Button>
                  </div>

                  {selectedApplication.status === 'pending' && (
                    <div className="space-y-4 pt-4 border-t">
                      <Button
                        onClick={() => handleApprove(selectedApplication.id)}
                        disabled={actionLoading}
                        className="w-full"
                      >
                        <ThumbsUp className="w-4 h-4 mr-2" />
                        Approve Application
                      </Button>

                      <Button
                        onClick={() => handleWaitlist(selectedApplication.id)}
                        disabled={actionLoading}
                        variant="secondary"
                        className="w-full"
                      >
                        <Pause className="w-4 h-4 mr-2" />
                        Move to Waitlist
                      </Button>

                      <div>
                        <Label htmlFor="rejection_reason">Rejection Reason</Label>
                        <Textarea
                          id="rejection_reason"
                          value={rejectionReason}
                          onChange={(e) => setRejectionReason(e.target.value)}
                          rows={3}
                          placeholder="Provide a reason for rejection..."
                        />
                        <Button
                          onClick={() => handleReject(selectedApplication.id, rejectionReason)}
                          disabled={actionLoading || !rejectionReason.trim()}
                          variant="destructive"
                          className="w-full mt-2"
                        >
                          <ThumbsDown className="w-4 h-4 mr-2" />
                          Reject Application
                        </Button>
                      </div>
                    </div>
                  )}
                  
                  {selectedApplication.status === 'approved' && (
                    <div className="space-y-4 pt-4 border-t">
                      <Alert className="bg-green-50 border-green-200">
                        <CheckCircle className="h-4 w-4 text-green-600" />
                        <AlertDescription className="text-green-900">
                          This application has been approved and the student is enrolled.
                        </AlertDescription>
                      </Alert>
                      
                      <Button
                        onClick={() => setResendEmailModalOpen(true)}
                        disabled={actionLoading}
                        variant="outline"
                        className="w-full"
                      >
                        <RefreshCw className="w-4 h-4 mr-2" />
                        Resend Approval Email
                      </Button>
                    </div>
                  )}
                  
                  {selectedApplication.status === 'waitlisted' && (
                    <div className="space-y-4 pt-4 border-t">
                      <Alert className="bg-yellow-50 border-yellow-200">
                        <Clock className="h-4 w-4 text-yellow-600" />
                        <AlertDescription className="text-yellow-900">
                          This application is on the waitlist.
                          {selectedApplication.migrated_to_window_id && (
                            <span className="block mt-1 text-xs text-yellow-700">
                              Migrated at: {selectedApplication.migrated_at ? new Date(selectedApplication.migrated_at).toLocaleString() : 'N/A'}
                            </span>
                          )}
                        </AlertDescription>
                      </Alert>
                      
                      <Button
                        onClick={() => handleOpenMigrateModal(selectedApplication)}
                        disabled={actionLoading}
                className="w-full bg-brand-accent hover:bg-brand-accent/90"
              >
                <ArrowRightLeft className="w-4 h-4 mr-2" />
                Migrate to Next Cohort
              </Button>
                      
                      <Button
                        onClick={() => handlePromoteFromWaitlist(selectedApplication.id)}
                        disabled={actionLoading}
                        className="w-full"
                      >
                        <TrendingUp className="w-4 h-4 mr-2" />
                        Promote to Pending Review
                      </Button>
                      
                      <Button
                        onClick={() => setWaitlistModalOpen(true)}
                        disabled={actionLoading}
                        variant="outline"
                        className="w-full"
                      >
                        <FileText className="w-4 h-4 mr-2" />
                        Send Waitlist Update
                      </Button>
                    </div>
                  )}
                </TabsContent>
              </Tabs>
            </>
          )}
        </DialogContent>
      </Dialog>

      {/* Bulk Action Modal */}
      <Dialog open={bulkActionModalOpen} onOpenChange={setBulkActionModalOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>
              Bulk {bulkAction && bulkAction.charAt(0).toUpperCase() + bulkAction.slice(1)} Applications
            </DialogTitle>
            <DialogDescription>
              You are about to {bulkAction} {selectedApplicationIds.length} application(s)
            </DialogDescription>
          </DialogHeader>

          {actionError && (
            <Alert variant="destructive">
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>{actionError}</AlertDescription>
            </Alert>
          )}

          <div className="space-y-4">
            {bulkAction === 'approve' && (
              <div>
                <Label htmlFor="bulk_custom_message">Custom Welcome Message (Optional)</Label>
                <Textarea
                  id="bulk_custom_message"
                  value={bulkCustomMessage}
                  onChange={(e) => setBulkCustomMessage(e.target.value)}
                  rows={4}
                  placeholder="Add a personalized message for the welcome email..."
                />
              </div>
            )}

            {bulkAction === 'reject' && (
              <div>
                <Label htmlFor="bulk_rejection_reason">Rejection Reason (Required)</Label>
                <Textarea
                  id="bulk_rejection_reason"
                  value={bulkRejectionReason}
                  onChange={(e) => setBulkRejectionReason(e.target.value)}
                  rows={4}
                  placeholder="Provide a reason for rejection..."
                  className={!bulkRejectionReason.trim() ? 'border-red-500' : ''}
                />
                {!bulkRejectionReason.trim() && (
                  <p className="text-sm text-red-600 mt-1">Rejection reason is required</p>
                )}
              </div>
            )}

            <Alert>
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>
                {bulkAction === 'approve' && 'This will create user accounts and enroll selected applicants in their courses. They will receive welcome emails with login credentials.'}
                {bulkAction === 'reject' && 'This will reject all selected applications and send rejection emails to the applicants.'}
                {bulkAction === 'waitlist' && 'This will move selected applications to the waitlist and send notification emails.'}
              </AlertDescription>
            </Alert>

            <div className="flex gap-2 justify-end pt-4 border-t">
              <Button
                variant="outline"
                onClick={() => {
                  setBulkActionModalOpen(false);
                  setBulkRejectionReason('');
                  setBulkCustomMessage('');
                  setActionError(null);
                }}
                disabled={actionLoading}
              >
                Cancel
              </Button>
              <Button
                onClick={executeBulkAction}
                disabled={actionLoading || (bulkAction === 'reject' && !bulkRejectionReason.trim())}
                variant={bulkAction === 'reject' ? 'destructive' : 'default'}
              >
                {actionLoading ? 'Processing...' : `${bulkAction && bulkAction.charAt(0).toUpperCase() + bulkAction.slice(1)} ${selectedApplicationIds.length} Application(s)`}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Resend Approval Email Modal */}
      <Dialog open={resendEmailModalOpen} onOpenChange={setResendEmailModalOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Resend Approval Email</DialogTitle>
            <DialogDescription>
              Resend the approval and welcome email to {selectedApplication?.full_name}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-wrap">{actionError}</AlertDescription>
              </Alert>
            )}

            <div className="flex items-center space-x-2">
              <Checkbox
                id="include_credentials"
                checked={resendWithCredentials}
                onCheckedChange={(checked) => setResendWithCredentials(checked as boolean)}
              />
              <Label htmlFor="include_credentials" className="cursor-pointer">
                Reset password and send new credentials
              </Label>
            </div>

            {resendWithCredentials && (
              <Alert className="bg-yellow-50 border-yellow-200">
                <AlertCircle className="h-4 w-4 text-yellow-600" />
                <AlertDescription className="text-yellow-900">
                  This will generate a new temporary password and force the user to change it on next login.
                </AlertDescription>
              </Alert>
            )}

            <div>
              <Label htmlFor="resend_message">Custom Message (Optional)</Label>
              <Textarea
                id="resend_message"
                value={resendCustomMessage}
                onChange={(e) => setResendCustomMessage(e.target.value)}
                rows={3}
                placeholder="Add a custom message to include in the email..."
              />
            </div>

            <div className="flex gap-2 justify-end pt-4 border-t">
              <Button
                variant="outline"
                onClick={() => {
                  setResendEmailModalOpen(false);
                  setResendWithCredentials(false);
                  setResendCustomMessage('');
                  setActionError(null);
                }}
                disabled={actionLoading}
              >
                Cancel
              </Button>
              <Button
                onClick={handleResendApprovalEmail}
                disabled={actionLoading}
              >
                {actionLoading ? 'Sending...' : 'Resend Email'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Waitlist Update Modal */}
      <Dialog open={waitlistModalOpen} onOpenChange={setWaitlistModalOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Send Waitlist Update</DialogTitle>
            <DialogDescription>
              Send a custom update email to {selectedApplication?.full_name}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-wrap">{actionError}</AlertDescription>
              </Alert>
            )}

            <div>
              <Label htmlFor="waitlist_message">Update Message *</Label>
              <Textarea
                id="waitlist_message"
                value={waitlistUpdateMessage}
                onChange={(e) => setWaitlistUpdateMessage(e.target.value)}
                rows={5}
                placeholder="Enter the update message to send to the applicant..."
                className={!waitlistUpdateMessage.trim() ? 'border-red-500' : ''}
              />
              {!waitlistUpdateMessage.trim() && (
                <p className="text-sm text-red-600 mt-1">Message is required</p>
              )}
            </div>

            <Alert>
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>
                This will send a personalized update email to the applicant about their waitlist status.
              </AlertDescription>
            </Alert>

            <div className="flex gap-2 justify-end pt-4 border-t">
              <Button
                variant="outline"
                onClick={() => {
                  setWaitlistModalOpen(false);
                  setWaitlistUpdateMessage('');
                  setActionError(null);
                }}
                disabled={actionLoading}
              >
                Cancel
              </Button>
              <Button
                onClick={handleSendWaitlistUpdate}
                disabled={actionLoading || !waitlistUpdateMessage.trim()}
              >
                {actionLoading ? 'Sending...' : 'Send Update'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Migrate to Next Cohort Modal */}
      <Dialog open={migrateModalOpen} onOpenChange={setMigrateModalOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <ArrowRightLeft className="w-5 h-5 text-brand-accent" />
              Migrate to Next Cohort
            </DialogTitle>
            <DialogDescription>
              Move {selectedApplication?.full_name}&apos;s waitlisted application to a new cohort
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-wrap">{actionError}</AlertDescription>
              </Alert>
            )}

            {/* Target cohort info */}
            {loadingNextCohort ? (
              <div className="flex items-center justify-center py-4 text-sm text-gray-500">
                <RefreshCw className="w-4 h-4 mr-2 animate-spin" /> Detecting next cohort...
              </div>
            ) : nextCohortInfo ? (
              <div className="p-4 rounded-lg border bg-brand/5 border-brand/20 space-y-2">
                <p className="text-sm font-semibold text-brand">
                  Target: {nextCohortInfo.cohort_label || `Window #${nextCohortInfo.window_id}`}
                </p>
                <div className="grid grid-cols-2 gap-2 text-xs text-brand-accent">
                  <span>Status: <strong>{nextCohortInfo.status}</strong></span>
                  <span>Enrolled: <strong>{nextCohortInfo.enrollment_count}{nextCohortInfo.max_students ? `/${nextCohortInfo.max_students}` : ''}</strong></span>
                  {nextCohortInfo.cohort_start && (
                    <span>Starts: <strong>{new Date(nextCohortInfo.cohort_start).toLocaleDateString()}</strong></span>
                  )}
                  <span>Type: <strong>{nextCohortInfo.effective_enrollment_type}</strong></span>
                </div>
                {nextCohortInfo.requires_payment && (
                  <Alert className="bg-amber-50 border-amber-200 mt-2">
                    <AlertCircle className="h-3.5 w-3.5 text-amber-600" />
                    <AlertDescription className="text-xs text-amber-800">
                      This cohort requires payment ({nextCohortInfo.effective_price} {nextCohortInfo.effective_currency}).
                      The student will need to pay before accessing content.
                    </AlertDescription>
                  </Alert>
                )}
              </div>
            ) : (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription>No available next cohort found for this course. Create a new application window first.</AlertDescription>
              </Alert>
            )}

            <div>
              <Label htmlFor="migrate_notes">Migration Notes (optional)</Label>
              <Textarea
                id="migrate_notes"
                value={migrateNotes}
                onChange={(e) => setMigrateNotes(e.target.value)}
                rows={3}
                placeholder="Reason for migration..."
              />
            </div>

            <div className="flex items-center space-x-2">
              <Checkbox
                id="migrate_send_email"
                checked={migrateSendEmail}
                onCheckedChange={(v) => setMigrateSendEmail(v as boolean)}
              />
              <Label htmlFor="migrate_send_email" className="text-sm">Send notification email to student</Label>
            </div>

            <div className="flex gap-2 justify-end pt-4 border-t">
              <Button
                variant="outline"
                onClick={() => {
                  setMigrateModalOpen(false);
                  setActionError(null);
                }}
                disabled={actionLoading}
              >
                Cancel
              </Button>
              <Button
                onClick={handleMigrateToNextCohort}
                disabled={actionLoading || !nextCohortInfo}
                className="bg-blue-600 hover:bg-blue-700"
              >
                {actionLoading ? 'Migrating...' : 'Confirm Migration'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Status Change Modal */}
      <Dialog open={statusChangeModalOpen} onOpenChange={setStatusChangeModalOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Change Application Status</DialogTitle>
            <DialogDescription>
              Update the status for {selectedApplication?.full_name}'s application
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-wrap">{actionError}</AlertDescription>
              </Alert>
            )}

            <div>
              <Label htmlFor="status_select">New Status *</Label>
              <select
                id="status_select"
                value={newStatus}
                onChange={(e) => setNewStatus(e.target.value)}
                className="w-full p-2 border rounded-md focus:outline-none focus:ring-2 focus:ring-primary"
              >
                <option value="">-- Select Status --</option>
                <option value="pending">Pending</option>
                <option value="approved">Approved</option>
                <option value="rejected">Rejected</option>
                <option value="waitlisted">Waitlisted</option>
                <option value="withdrawn">Withdrawn</option>
              </select>
              {!newStatus && (
                <p className="text-sm text-red-600 mt-1">Please select a status</p>
              )}
            </div>

            <div>
              <Label htmlFor="status_reason">Reason (Optional)</Label>
              <Textarea
                id="status_reason"
                value={statusChangeReason}
                onChange={(e) => setStatusChangeReason(e.target.value)}
                rows={3}
                placeholder="Provide a reason for this status change (optional)..."
              />
              <p className="text-xs text-gray-500 mt-1">
                This reason will be logged for audit purposes.
              </p>
            </div>

            {selectedApplication && newStatus && newStatus !== selectedApplication.status && (
              <Alert>
                <AlertCircle className="h-4 w-4" />
                <AlertDescription>
                  Changing status from <strong>{selectedApplication.status}</strong> to <strong>{newStatus}</strong>.
                  {newStatus === 'approved' && ' This will enroll the student in the course.'}
                  {newStatus === 'rejected' && ' This will send a rejection notification email.'}
                  {newStatus === 'waitlisted' && ' This will move the applicant to the waitlist.'}
                </AlertDescription>
              </Alert>
            )}

            <div className="flex gap-2 justify-end pt-4 border-t">
              <Button
                variant="outline"
                onClick={() => {
                  setStatusChangeModalOpen(false);
                  setNewStatus('');
                  setStatusChangeReason('');
                  setActionError(null);
                }}
                disabled={actionLoading}
              >
                Cancel
              </Button>
              <Button
                onClick={handleChangeStatus}
                disabled={actionLoading || !newStatus || newStatus === selectedApplication?.status}
              >
                {actionLoading ? 'Updating...' : 'Update Status'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Custom Email Modal */}
      <Dialog open={customEmailModalOpen} onOpenChange={setCustomEmailModalOpen}>
        <DialogContent className="max-w-[95vw] sm:max-w-[500px] md:max-w-[600px] max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base sm:text-lg">
              <Send className="w-4 h-4 sm:w-5 sm:h-5 text-green-600" />
              Send Custom Email to Applicants
            </DialogTitle>
            <DialogDescription className="text-sm">
              Send personalized emails to all applicants. First 10 get individual personalized emails, remaining recipients receive a single BCC email to ensure efficient delivery.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 sm:space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-line text-sm">
                  {actionError}
                </AlertDescription>
              </Alert>
            )}
            
            {/* Current filters info */}
            <div className="bg-brand/5 border border-brand/20 rounded-lg p-2 sm:p-3">
              <h4 className="font-medium text-brand mb-2 text-sm sm:text-base">Email Recipients & Strategy:</h4>
              <div className="text-xs sm:text-sm text-brand-accent space-y-1">
                <div>• Course Filter: {filters.course_id 
                  ? courses.find(c => c.id.toString() === filters.course_id)?.title || `Course ID: ${filters.course_id}`
                  : 'All Courses'}</div>
                <div>• Cohort: {selectedCohort ? selectedCohort.label : 'All Cohorts'}</div>
                <div>• Status Filter: {filters.status === 'all' ? 'All Statuses' : filters.status}</div>
              </div>
              {applications.length > 0 && (
                <div className="mt-2">
                  <div className="text-xs sm:text-sm font-medium text-brand">
                    Total Recipients: {applications.length} applicant(s)
                  </div>
                  <div className="text-xs text-brand-accent mt-1">
                    {applications.length <= 10 
                      ? `All ${applications.length} recipients will receive individual personalized emails`
                      : `First 10 will receive individual personalized emails, remaining ${applications.length - 10} will receive a single BCC email`
                    }
                  </div>
                </div>
              )}
            </div>

            <div className="space-y-2">
              <Label htmlFor="custom-email-subject" className="text-sm">Email Subject *</Label>
              <Input
                id="custom-email-subject"
                placeholder="Enter email subject..."
                value={customEmailSubject}
                onChange={(e) => setCustomEmailSubject(e.target.value)}
                maxLength={200}
                className="text-sm"
              />
              <div className="text-xs text-gray-500">
                {customEmailSubject.length}/200 characters
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="custom-email-message" className="text-sm">Email Message *</Label>
              <Textarea
                id="custom-email-message"
                placeholder="Enter your message here...&#10;&#10;This message will be included in a professionally formatted email template with header and footer."
                value={customEmailMessage}
                onChange={(e) => setCustomEmailMessage(e.target.value)}
                rows={6}
                maxLength={2000}
                className="text-sm resize-none"
              />
              <div className="text-xs text-gray-500">
                {customEmailMessage.length}/2000 characters
              </div>
            </div>

            <div className="bg-green-50 border border-green-200 rounded-lg p-2 sm:p-3">
              <div className="flex items-center gap-2 text-green-700">
                <span>💬</span>
                <span className="font-medium text-sm">Auto-Included Features</span>
              </div>
              <div className="text-xs sm:text-sm text-green-600 mt-1">
                <div>• WhatsApp help link (250780784924) for quick support</div>
                <div>• WhatsApp communication channel invitation to join the learning community</div>
                <div>• Professional email template with headers and footers</div>
              </div>
            </div>

            <div className="flex flex-col sm:flex-row justify-end space-y-2 sm:space-y-0 sm:space-x-2 pt-2">
              <Button
                variant="outline"
                onClick={() => {
                  setCustomEmailModalOpen(false);
                  setCustomEmailSubject('');
                  setCustomEmailMessage('');
                  setActionError(null);
                }}
                disabled={customEmailLoading}
                className="w-full sm:w-auto text-sm"
              >
                Cancel
              </Button>
              <Button
                onClick={handleCustomEmail}
                disabled={customEmailLoading || !customEmailSubject.trim() || !customEmailMessage.trim()}
                className="bg-green-600 hover:bg-green-700 w-full sm:w-auto text-sm"
              >
                {customEmailLoading ? (
                  <>
                    <RefreshCw className="w-3 h-3 sm:w-4 sm:h-4 mr-2 animate-spin" />
                    Sending...
                  </>
                ) : (
                  <>
                    <Send className="w-3 h-3 sm:w-4 sm:h-4 mr-2" />
                    Send Email
                  </>
                )}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Failed Emails Modal */}
      <Dialog open={showFailedEmailsModal} onOpenChange={setShowFailedEmailsModal}>
        <DialogContent className="max-w-[95vw] sm:max-w-[600px] md:max-w-[700px] max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base sm:text-lg">
              <AlertCircle className="w-4 h-4 sm:w-5 sm:h-5 text-red-600" />
              Failed Email Recipients ({failedEmails.length})
            </DialogTitle>
            <DialogDescription className="text-sm">
              The following recipients could not receive the email. You can retry sending to these addresses.
            </DialogDescription>
          </DialogHeader>
          
          <div className="space-y-4">
            {actionError && (
              <Alert variant="destructive">
                <AlertCircle className="h-4 w-4" />
                <AlertDescription className="whitespace-pre-line text-sm">
                  {actionError}
                </AlertDescription>
              </Alert>
            )}

            {/* Failed emails list */}
            <div className="border rounded-lg p-3 max-h-60 overflow-y-auto">
              <h4 className="font-medium text-sm mb-3 text-red-700">Failed Recipients:</h4>
              <div className="space-y-2">
                {failedEmails.map((failed, index) => (
                  <div key={index} className="bg-red-50 border border-red-200 rounded-lg p-3">
                    <div className="flex justify-between items-start">
                      <div className="flex-1">
                        <p className="font-medium text-sm text-red-900">
                          {failed.recipient_name}
                        </p>
                        <p className="text-xs text-red-700">{failed.email}</p>
                        <p className="text-xs text-red-600 mt-1">
                          Error: {failed.error}
                        </p>
                      </div>
                      <span className="text-xs text-red-500 bg-red-100 px-2 py-1 rounded">
                        Failed
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* Email details */}
            <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
              <h4 className="font-medium text-blue-900 mb-2 text-sm">Email Details:</h4>
              <div className="text-xs text-blue-700 space-y-1">
                <div><strong>Subject:</strong> {customEmailSubject}</div>
                <div><strong>Message:</strong> {customEmailMessage.substring(0, 100)}...</div>
              </div>
            </div>

            {/* Action buttons */}
            <div className="flex flex-col sm:flex-row justify-end space-y-2 sm:space-y-0 sm:space-x-2 pt-2">
              <Button
                variant="outline"
                onClick={() => {
                  setShowFailedEmailsModal(false);
                  setActionError(null);
                }}
                disabled={retryEmailsLoading}
                className="w-full sm:w-auto text-sm"
              >
                Close
              </Button>
              <Button
                onClick={handleRetryFailedEmails}
                disabled={retryEmailsLoading || failedEmails.length === 0}
                className="bg-orange-600 hover:bg-orange-700 w-full sm:w-auto text-sm"
              >
                {retryEmailsLoading ? (
                  <>
                    <RefreshCw className="w-3 h-3 sm:w-4 sm:h-4 mr-2 animate-spin" />
                    Retrying...
                  </>
                ) : (
                  <>
                    <RefreshCw className="w-3 h-3 sm:w-4 sm:h-4 mr-2" />
                    Retry Failed Emails ({failedEmails.length})
                  </>
                )}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
