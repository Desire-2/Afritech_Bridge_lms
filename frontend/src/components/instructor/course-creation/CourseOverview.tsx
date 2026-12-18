"use client";

import React, { useState } from 'react';
import { Course, Assignment, Project, Quiz } from '@/types/api';
import CourseCreationService from '@/services/course-creation.service';
import { uploadMedia, MediaUploadError } from '@/services/media-upload.service';

interface CourseOverviewProps {
  course: Course;
  assessments: {
    quizzes: Quiz[];
    assignments: Assignment[];
    projects: Project[];
  } | null;
  onCourseUpdate: (course: Course) => void;
}

const CourseOverview: React.FC<CourseOverviewProps> = ({ 
  course, 
  assessments, 
  onCourseUpdate 
}) => {
  const [isEditing, setIsEditing] = useState(false);
  const [editForm, setEditForm] = useState({
    title: course.title,
    description: course.description,
    learning_objectives: course.learning_objectives || '',
    target_audience: course.target_audience || '',
    estimated_duration: course.estimated_duration || '',
    thumbnail_url: course.thumbnail_url || null,
  });
  const [loading, setLoading] = useState(false);

  // R2 cover (additive — thumbnail URL flow below untouched)
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [coverProgress, setCoverProgress] = useState<number | null>(null);
  const coverKey = (course as any).cover_image_key as string | undefined;

  const handleSave = async () => {
    try {
      setLoading(true);
      const updatedCourse = await CourseCreationService.updateCourse(course.id, editForm);

      // Cover uploaded after the save so the key is namespaced under the
      // existing course; only the key is PUT back (old object deleted
      // server-side after commit).
      if (coverFile) {
        setCoverProgress(0);
        try {
          const uploaded = await uploadMedia(coverFile, {
            purpose: 'cover',
            courseId: course.id,
            onProgress: setCoverProgress,
          });
          const withCover = await CourseCreationService.updateCourse(course.id, {
            cover_image_key: uploaded.key,
          } as any);
          onCourseUpdate(withCover);
          setCoverFile(null);
        } catch (err) {
          alert(
            `Course saved, but the cover image failed: ${err instanceof MediaUploadError ? err.message : 'upload error'}`
          );
          onCourseUpdate(updatedCourse);
        } finally {
          setCoverProgress(null);
        }
      } else {
        onCourseUpdate(updatedCourse);
      }
      setIsEditing(false);
    } catch (error) {
      console.error('Error updating course:', error);
      alert('Failed to update course');
    } finally {
      setLoading(false);
    }
  };

  const handlePublishToggle = async () => {
    try {
      setLoading(true);
      const updatedCourse = await CourseCreationService.updateCourse(course.id, {
        is_published: !course.is_published
      });
      onCourseUpdate(updatedCourse);
    } catch (error) {
      console.error('Error toggling publish status:', error);
      alert('Failed to update publish status');
    } finally {
      setLoading(false);
    }
  };

  const totalModules = course.modules?.length || 0;
  const totalLessons = course.modules?.reduce((sum, module) => sum + (module.lessons?.length || 0), 0) || 0;
  const totalAssessments = (assessments?.quizzes?.length || 0) + 
                          (assessments?.assignments?.length || 0) + 
                          (assessments?.projects?.length || 0);

  return (
    <div className="space-y-4 sm:space-y-6">
      {/* Course Statistics */}
      <div className="grid grid-cols-2 sm:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4 lg:gap-6">
        <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
          <div className="flex items-center">
            <div className="p-1.5 sm:p-2 bg-blue-100 dark:bg-blue-900/20 rounded-lg">
              <span className="text-lg sm:text-2xl">📚</span>
            </div>
            <div className="ml-2.5 sm:ml-4 min-w-0">
              <p className="text-xs sm:text-sm font-medium text-slate-600 dark:text-slate-400 truncate">Modules</p>
              <p className="text-lg sm:text-2xl font-bold text-slate-900 dark:text-white">{totalModules}</p>
            </div>
          </div>
        </div>

        <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
          <div className="flex items-center">
            <div className="p-1.5 sm:p-2 bg-green-100 dark:bg-green-900/20 rounded-lg">
              <span className="text-lg sm:text-2xl">📄</span>
            </div>
            <div className="ml-2.5 sm:ml-4 min-w-0">
              <p className="text-xs sm:text-sm font-medium text-slate-600 dark:text-slate-400 truncate">Lessons</p>
              <p className="text-lg sm:text-2xl font-bold text-slate-900 dark:text-white">{totalLessons}</p>
            </div>
          </div>
        </div>

        <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
          <div className="flex items-center">
            <div className="p-1.5 sm:p-2 bg-purple-100 dark:bg-purple-900/20 rounded-lg">
              <span className="text-lg sm:text-2xl">📝</span>
            </div>
            <div className="ml-2.5 sm:ml-4 min-w-0">
              <p className="text-xs sm:text-sm font-medium text-slate-600 dark:text-slate-400 truncate">Assessments</p>
              <p className="text-lg sm:text-2xl font-bold text-slate-900 dark:text-white">{totalAssessments}</p>
            </div>
          </div>
        </div>

        <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
          <div className="flex items-center">
            <div className="p-1.5 sm:p-2 bg-orange-100 dark:bg-orange-900/20 rounded-lg">
              <span className="text-lg sm:text-2xl">👥</span>
            </div>
            <div className="ml-2.5 sm:ml-4 min-w-0">
              <p className="text-xs sm:text-sm font-medium text-slate-600 dark:text-slate-400 truncate">Students</p>
              <p className="text-lg sm:text-2xl font-bold text-slate-900 dark:text-white">0</p>
            </div>
          </div>
        </div>
      </div>

      {/* Course Information */}
      <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4 sm:mb-6">
          <h3 className="text-base sm:text-lg font-semibold text-slate-900 dark:text-white">
            Course Information
          </h3>
          <div className="flex items-center gap-2 sm:gap-3">
            <button
              onClick={handlePublishToggle}
              disabled={loading}
              className={`px-3 sm:px-4 py-1.5 sm:py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5 ${
                course.is_published
                  ? 'bg-red-100 text-red-700 hover:bg-red-200 dark:bg-red-900/20 dark:text-red-400 dark:hover:bg-red-900/30'
                  : 'bg-green-100 text-green-700 hover:bg-green-200 dark:bg-green-900/20 dark:text-green-400 dark:hover:bg-green-900/30'
              }`}
            >
              {loading && (
                <svg className="animate-spin h-3.5 w-3.5" viewBox="0 0 24 24" fill="none">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                </svg>
              )}
              {loading ? 'Updating...' : (course.is_published ? 'Unpublish' : 'Publish')}
            </button>
            <button
              onClick={() => setIsEditing(!isEditing)}
              disabled={loading}
              className="px-3 sm:px-4 py-1.5 sm:py-2 bg-blue-100 text-blue-700 hover:bg-blue-200 dark:bg-blue-900/20 dark:text-blue-400 dark:hover:bg-blue-900/30 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isEditing ? 'Cancel' : 'Edit'}
            </button>
          </div>
        </div>

        {isEditing ? (
          <div className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-2">
                Course Title
              </label>
              <input
                type="text"
                value={editForm.title}
                onChange={(e) => setEditForm({ ...editForm, title: e.target.value })}
                className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
              />
            </div>
            
            <div>
              <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-2">
                Description
              </label>
              <textarea
                value={editForm.description}
                onChange={(e) => setEditForm({ ...editForm, description: e.target.value })}
                rows={3}
                className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
              />
            </div>

            {/* Thumbnail Upload */}
            <div>
              <div className="flex items-center justify-between mb-2">
                <label className="block text-sm font-medium text-slate-700 dark:text-slate-300">
                  Course Thumbnail
                </label>
                <span className="text-xs text-slate-400">Optional</span>
              </div>
              <div className="flex items-start gap-4">
                <div className="w-32 h-20 rounded-lg overflow-hidden border border-slate-200 dark:border-slate-600 bg-slate-50 dark:bg-slate-700 flex-shrink-0 flex items-center justify-center">
                  {editForm.thumbnail_url ? (
                    <img
                      src={editForm.thumbnail_url}
                      alt="Course thumbnail preview"
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <svg className="w-8 h-8 text-slate-300 dark:text-slate-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z" />
                    </svg>
                  )}
                </div>
                <div className="flex-1 space-y-2">
                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={editForm.thumbnail_url || ''}
                      onChange={(e) => setEditForm(prev => ({ ...prev, thumbnail_url: e.target.value || null }))}
                      placeholder="Paste image URL..."
                      className="flex-1 px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
                    />
                    <label className="cursor-pointer inline-flex items-center px-3 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 transition-colors text-sm font-medium shrink-0">
                      <svg className="w-4 h-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-8l-4-4m0 0L8 8m4-4v12" />
                      </svg>
                      Upload
                      <input
                        type="file"
                        accept="image/*"
                        className="hidden"
                        onChange={async (e) => {
                          const file = e.target.files?.[0];
                          if (!file) return;
                          try {
                            const { FileUploadService } = await import('@/services/file-upload.service');
                            const result = await FileUploadService.uploadFile(file, {
                              folder: 'course-thumbnails'
                            });
                            setEditForm(prev => ({ ...prev, thumbnail_url: result.url }));
                          } catch (err: any) {
                            alert('Failed to upload thumbnail: ' + (err.message || 'Unknown error'));
                          }
                        }}
                      />
                    </label>
                  </div>
                  {editForm.thumbnail_url && (
                    <button
                      type="button"
                      onClick={() => setEditForm(prev => ({ ...prev, thumbnail_url: null }))}
                      className="text-xs text-red-500 hover:text-red-700 dark:text-red-400 dark:hover:text-red-300"
                    >
                      Remove thumbnail
                    </button>
                  )}
                  <p className="text-xs text-slate-400">Upload a 16:9 image or paste a URL. Recommended size: 1280x720px.</p>
                </div>
              </div>

              {/* R2 cover (additive) */}
              <div className="mt-3 rounded-lg border border-dashed border-slate-300 dark:border-slate-600 p-3">
                <div className="flex items-center justify-between gap-2 text-sm">
                  <span className="text-slate-600 dark:text-slate-300">
                    Cover image (R2):{' '}
                    <span className="text-xs text-slate-400">
                      {coverFile ? coverFile.name : coverKey ? 'Attached' : 'No file selected'}
                    </span>
                  </span>
                  <label className="cursor-pointer text-xs font-medium text-blue-600 hover:underline shrink-0">
                    Choose file
                    <input
                      type="file"
                      accept="image/jpeg,image/png,image/webp"
                      className="hidden"
                      onChange={(e) => {
                        setCoverFile(e.target.files?.[0] || null);
                        e.target.value = '';
                      }}
                    />
                  </label>
                </div>
                {coverProgress !== null && (
                  <div className="mt-2 h-2 w-full rounded bg-slate-200 dark:bg-slate-700 overflow-hidden">
                    <div className="h-2 bg-blue-500 transition-all" style={{ width: `${coverProgress}%` }} />
                  </div>
                )}
                <p className="mt-1 text-xs text-slate-400">
                  Stored in R2 (max 10 MB, JPEG/PNG/WebP). Saved with the course.
                </p>
              </div>
            </div>
            
            <div>
              <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-2">
                Learning Objectives
              </label>
              <textarea
                value={editForm.learning_objectives}
                onChange={(e) => setEditForm({ ...editForm, learning_objectives: e.target.value })}
                rows={3}
                className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
                placeholder="What will students learn from this course?"
              />
            </div>
            
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-2">
                  Target Audience
                </label>
                <input
                  type="text"
                  value={editForm.target_audience}
                  onChange={(e) => setEditForm({ ...editForm, target_audience: e.target.value })}
                  className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
                  placeholder="e.g., Beginners, Intermediate developers"
                />
              </div>
              
              <div>
                <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-2">
                  Estimated Duration
                </label>
                <input
                  type="text"
                  value={editForm.estimated_duration}
                  onChange={(e) => setEditForm({ ...editForm, estimated_duration: e.target.value })}
                  className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-slate-700 dark:text-white"
                  placeholder="e.g., 4 weeks, 20 hours"
                />
              </div>
            </div>
            
            <div className="flex justify-end space-x-3 pt-4">
              <button
                onClick={() => setIsEditing(false)}
                disabled={loading}
                className="px-4 py-2 text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                Cancel
              </button>
              <button
                onClick={handleSave}
                disabled={loading}
                className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
              >
                {loading && (
                  <svg className="animate-spin h-4 w-4" viewBox="0 0 24 24" fill="none">
                    <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                  </svg>
                )}
                {loading ? 'Saving...' : 'Save Changes'}
              </button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div>
              <h4 className="font-medium text-slate-900 dark:text-white">Title</h4>
              <p className="text-slate-600 dark:text-slate-400">{course.title}</p>
            </div>
            
            <div>
              <h4 className="font-medium text-slate-900 dark:text-white">Description</h4>
              <p className="text-slate-600 dark:text-slate-400">{course.description}</p>
            </div>
            
            {course.learning_objectives && (
              <div>
                <h4 className="font-medium text-slate-900 dark:text-white">Learning Objectives</h4>
                <p className="text-slate-600 dark:text-slate-400">{course.learning_objectives}</p>
              </div>
            )}
            
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {course.target_audience && (
                <div>
                  <h4 className="font-medium text-slate-900 dark:text-white">Target Audience</h4>
                  <p className="text-slate-600 dark:text-slate-400">{course.target_audience}</p>
                </div>
              )}
              
              {course.estimated_duration && (
                <div>
                  <h4 className="font-medium text-slate-900 dark:text-white">Estimated Duration</h4>
                  <p className="text-slate-600 dark:text-slate-400">{course.estimated_duration}</p>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Quick Actions */}
      <div className="bg-white dark:bg-slate-800 rounded-lg shadow-sm border border-slate-200 dark:border-slate-700 p-4 sm:p-6">
        <h3 className="text-base sm:text-lg font-semibold text-slate-900 dark:text-white mb-3 sm:mb-4">
          Quick Actions
        </h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 sm:gap-4">
          <button className="p-3 sm:p-4 border border-slate-200 dark:border-slate-600 rounded-lg hover:bg-slate-50 dark:hover:bg-slate-700 transition-colors text-left">
            <div className="text-xl sm:text-2xl mb-1.5 sm:mb-2">📚</div>
            <h4 className="text-sm sm:text-base font-medium text-slate-900 dark:text-white">Add Module</h4>
            <p className="text-xs sm:text-sm text-slate-600 dark:text-slate-400">Create a new module with lessons</p>
          </button>
          
          <button className="p-3 sm:p-4 border border-slate-200 dark:border-slate-600 rounded-lg hover:bg-slate-50 dark:hover:bg-slate-700 transition-colors text-left">
            <div className="text-xl sm:text-2xl mb-1.5 sm:mb-2">📝</div>
            <h4 className="text-sm sm:text-base font-medium text-slate-900 dark:text-white">Create Assignment</h4>
            <p className="text-xs sm:text-sm text-slate-600 dark:text-slate-400">Add a new assignment</p>
          </button>
          
          <button className="p-3 sm:p-4 border border-slate-200 dark:border-slate-600 rounded-lg hover:bg-slate-50 dark:hover:bg-slate-700 transition-colors text-left sm:col-span-2 lg:col-span-1">
            <div className="text-xl sm:text-2xl mb-1.5 sm:mb-2">🎯</div>
            <h4 className="text-sm sm:text-base font-medium text-slate-900 dark:text-white">Create Project</h4>
            <p className="text-xs sm:text-sm text-slate-600 dark:text-slate-400">Define a multi-part project</p>
          </button>
        </div>
      </div>
    </div>
  );
};

export default CourseOverview;