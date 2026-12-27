import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { AppEvents } from '../constants/events';
import { ArchiveExportDialog } from './ArchiveExportDialog';
import type { OpenedProject } from './types';
import { useNavigate } from 'react-router';
import { toast } from 'react-toastify';
import { getEffectiveWorkingDir } from '../utils/workingDir';
import {
  ensureProject,
  listProjects,
  openProjectFolder,
  readActiveProject,
  refreshProjectRegistry,
  saveProjectArchive,
  type ProjectRecord,
} from './projectStore';

interface ProjectContextValue {
  activeProject: ProjectRecord | null;
  projects: ProjectRecord[];
  isLoading: boolean;
  refreshProjects: () => Promise<void>;
  selectProject: (project: ProjectRecord) => void;
  openFolder: () => Promise<ProjectRecord | null>;
}

const ProjectContext = createContext<ProjectContextValue | null>(null);

export function ProjectProvider({ children }: { children: React.ReactNode }) {
  const navigate = useNavigate();
  const [exportRoot, setExportRoot] = useState<string | null>(null);
  const resume = useCallback(
    (project: OpenedProject) => {
      window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED));
      navigate(
        project.resumeSessionId
          ? `/pair?resumeSessionId=${encodeURIComponent(project.resumeSessionId)}`
          : '/?projectChat=1'
      );
    },
    [navigate]
  );
  const [projects, setProjects] = useState<ProjectRecord[]>(() => listProjects());
  const [activeProject, setActiveProject] = useState<ProjectRecord | null>(() =>
    readActiveProject()
  );
  const [isLoading, setIsLoading] = useState(true);

  const refreshProjects = useCallback(async () => {
    await refreshProjectRegistry();
    setProjects(listProjects());
    setActiveProject(readActiveProject());
  }, []);

  useEffect(() => {
    let cancelled = false;
    void getEffectiveWorkingDir()
      .then(async (rootPath) => {
        if (cancelled) return;
        if (!rootPath) {
          setIsLoading(false);
          return;
        }
        await refreshProjectRegistry();
        // Start without auto-registering a default project folder.
        // users can start temporary chats directly or open/create their own project.
        const project = readActiveProject() ?? listProjects()[0] ?? null;
        if (cancelled) return;
        setActiveProject(project);
        setProjects(listProjects());
        setIsLoading(false);
      })
      .catch((error) => {
        console.error('项目初始化失败', error);
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const selectProject = useCallback((project: ProjectRecord) => {
    if (project.temporary) return;
    void ensureProject(project.rootPath).then(() => setProjects(listProjects()));
    setActiveProject(project);
    setProjects(listProjects());
  }, []);

  const openFolder = useCallback(async () => {
    const project = await openProjectFolder();
    if (!project) return null;
    setActiveProject(project);
    setProjects(listProjects());
    return project;
  }, []);

  useEffect(() => {
    const open = async (fromLaunch = false) => {
      try {
        if (!fromLaunch) {
          const project = await openFolder();
          if (project) resume(project);
          return;
        }
        // A second instance may have arrived before this window subscribed.
        for (;;) {
          const project = await window.electron.projects.openArchive?.(false, true);
          if (!project) break;
          await refreshProjects();
          resume(project);
        }
      } catch (error) {
        toast.error(String(error));
      }
    };
    const unsubscribe = window.electron.projects.onOpenRequested?.(open);
    if (unsubscribe) void open(true);
    return unsubscribe;
  }, [openFolder, refreshProjects, resume]);

  useEffect(
    () =>
      window.electron.projects.onArchiveAction?.((action) => {
        if (action === 'exportProject' && activeProject) setExportRoot(activeProject.rootPath);
        if (action === 'importConversation') {
          void window.electron.projects
            .openArchive?.(true)
            .then(async (project) => {
              if (!project) return;
              await refreshProjects();
              resume(project);
            })
            .catch((error: unknown) => toast.error(String(error)));
        }
      }),
    [activeProject, refreshProjects, resume]
  );

  useEffect(
    () =>
      window.electron.projects.onSaveRequested?.(() => {
        if (!activeProject) return;
        void saveProjectArchive(activeProject.rootPath)
          .then((file) => {
            if (!file) return;
            void refreshProjects();
            toast.success(file);
          })
          .catch((error: unknown) => toast.error(String(error)));
      }),
    [activeProject, refreshProjects]
  );

  const value = useMemo(
    () => ({
      activeProject,
      projects,
      isLoading,
      refreshProjects,
      selectProject,
      openFolder,
    }),
    [activeProject, isLoading, openFolder, projects, refreshProjects, selectProject]
  );

  return (
    <ProjectContext.Provider value={value}>
      {children}
      {exportRoot && (
        <ArchiveExportDialog
          onClose={() => setExportRoot(null)}
          onExport={(include) => saveProjectArchive(exportRoot, true, include)}
        />
      )}
    </ProjectContext.Provider>
  );
}

export function useProject(): ProjectContextValue {
  const value = useContext(ProjectContext);
  if (value) return value;
  // Keep isolated renderer tests and embedders working when they render Hub
  // without the full application shell. The desktop shell always supplies the
  // provider and therefore gets the real project lifecycle.
  return {
    activeProject: null,
    projects: [],
    isLoading: false,
    refreshProjects: async () => {},
    selectProject: () => {},
    openFolder: async () => null,
  };
}
