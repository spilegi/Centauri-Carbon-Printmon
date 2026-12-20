import { BrowserRouter, Link, Route, Routes } from 'react-router-dom';
import { AuthProvider, RequireAuth } from './auth';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Layout } from './components/Layout';
import { EmptyState } from './components/EmptyState';
import { LiveProvider } from './live';
import { ToastProvider } from './toast';
import { AssistantPage } from './pages/Assistant';
import { DashboardPage } from './pages/Dashboard';
import { FailuresPage } from './pages/Failures';
import { HealthPage } from './pages/Health';
import { HistoryPage } from './pages/History';
import { LoginPage } from './pages/Login';
import { MaintenancePage } from './pages/Maintenance';
import { PrinterDetailPage } from './pages/PrinterDetail';
import { StatsPage } from './pages/Stats';
import { AISettingsPage } from './pages/settings/AISettings';
import { MonitoringSettingsPage } from './pages/settings/Monitoring';
import { PrinterSettingsPage } from './pages/settings/PrinterSettings';
import { SystemSettingsPage } from './pages/settings/System';

function NotFoundPage() {
  return (
    <div className="page">
      <EmptyState
        title="Page not found"
        hint="The page you are looking for does not exist."
        action={
          <Link to="/" className="btn btn-primary" title="Back to dashboard">
            Back to dashboard
          </Link>
        }
      />
    </div>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
    <BrowserRouter>
      <ToastProvider>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              element={
                <RequireAuth>
                  <LiveProvider>
                    <Layout />
                  </LiveProvider>
                </RequireAuth>
              }
            >
              <Route index element={<DashboardPage />} />
              <Route path="/printer/:id" element={<PrinterDetailPage />} />
              <Route path="/history" element={<HistoryPage />} />
              <Route path="/failures" element={<FailuresPage />} />
              <Route path="/assistant" element={<AssistantPage />} />
              <Route path="/stats" element={<StatsPage />} />
              <Route path="/health" element={<HealthPage />} />
              <Route path="/maintenance" element={<MaintenancePage />} />
              <Route path="/settings/printer/:id" element={<PrinterSettingsPage />} />
              <Route path="/settings/ai" element={<AISettingsPage />} />
              <Route path="/settings/monitoring" element={<MonitoringSettingsPage />} />
              <Route path="/settings/system" element={<SystemSettingsPage />} />
              <Route path="*" element={<NotFoundPage />} />
            </Route>
          </Routes>
        </AuthProvider>
      </ToastProvider>
    </BrowserRouter>
    </ErrorBoundary>
  );
}
