import { useEffect } from 'react'
import LocalFilesPage from '@/features/desktop/LocalFilesPage'
import { desktopBridge } from '@/features/desktop/bridge'
import { BrowserRouter, Navigate, Outlet, Route, Routes, useLocation } from 'react-router'
import { AppShell } from '@/components/AppShell'
import { useAuthStore } from '@/features/auth/store'
import AuthPage from '@/pages/AuthPage'
import CreatePage from '@/pages/CreatePage'
import KnowledgePage from '@/pages/KnowledgePage'
import ProjectDetailPage from '@/pages/ProjectDetailPage'
import ProjectsPage from '@/pages/ProjectsPage'
import ThemePreviewPage from '@/pages/ThemePreviewPage'
import { RequireAuth } from '@/routes/RequireAuth'

export default function App() {
  const restore = useAuthStore((state) => state.restore)

  useEffect(() => {
    void restore()
    return desktopBridge?.onSessionChanged(() => void restore())
  }, [restore])

  return (
    <BrowserRouter>
      <Routes>
        <Route path="/local-files" element={<LocalFilesPage />} />
        <Route path="/login" element={<AuthPage />} />
        <Route path="/themes/:themeId" element={<ThemePreviewPage />} />

        <Route
          element={
            <RequireAuth>
              <AppShell>
                <Outlet />
              </AppShell>
            </RequireAuth>
          }
        >
          <Route path="/documents" element={<Navigate to="/create" replace />} />
          <Route path="/projects" element={<ProjectsPage />} />
          <Route path="/knowledge" element={<KnowledgePage />} />
          <Route path="/create" element={<CreateRoute />} />
          <Route path="/projects/:projectId" element={<ProjectDetailPage />} />
        </Route>

        <Route path="*" element={<Navigate to="/create" replace />} />
      </Routes>
    </BrowserRouter>
  )
}

function CreateRoute() {
  const location = useLocation()
  return <CreatePage key={location.key} />
}
