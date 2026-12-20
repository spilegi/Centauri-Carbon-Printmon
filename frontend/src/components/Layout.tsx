import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth';
import { useLive } from '../live';
import type { LiveMode } from '../live';
import { ThemeToggle } from './ThemeToggle';

const NAV_SECTIONS: { title: string; items: { to: string; label: string; end?: boolean }[] }[] = [
  {
    title: 'Monitor',
    items: [
      { to: '/', label: 'Dashboard', end: true },
      { to: '/history', label: 'History' },
      { to: '/failures', label: 'Failures' },
      { to: '/assistant', label: 'Assistant' },
    ],
  },
  {
    title: 'Insights',
    items: [
      { to: '/stats', label: 'Stats' },
      { to: '/health', label: 'Health' },
      { to: '/maintenance', label: 'Maintenance' },
    ],
  },
  {
    title: 'Settings',
    items: [
      { to: '/settings/ai', label: 'AI' },
      { to: '/settings/monitoring', label: 'Monitoring' },
      { to: '/settings/system', label: 'System' },
    ],
  },
];

function LiveIndicator({ mode }: { mode: LiveMode }) {
  const map: Record<LiveMode, { cls: string; label: string; title: string }> = {
    live: { cls: 'dot-ok', label: 'Live', title: 'WebSocket connected — updates are pushed live' },
    polling: { cls: 'dot-warn', label: 'Polling', title: 'WebSocket down — polling every 5s' },
    offline: { cls: 'dot-err', label: 'Offline', title: 'Cannot reach the PrintGuard server' },
    connecting: { cls: 'dot-muted', label: '…', title: 'Connecting' },
  };
  const m = map[mode];
  return (
    <span className="live-indicator" title={m.title}>
      <span className={`dot ${m.cls}`} aria-hidden="true" />
      {m.label}
    </span>
  );
}

export function Layout() {
  const { username, logout } = useAuth();
  const { mode, lastError } = useLive();
  const navigate = useNavigate();

  const onLogout = async () => {
    await logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            ◈
          </span>
          <span className="brand-name">PrintGuard</span>
        </div>
        <nav className="nav" aria-label="Main navigation">
          {NAV_SECTIONS.map((section) => (
            <div key={section.title} className="nav-section">
              <div className="nav-section-title">{section.title}</div>
              {section.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  className={({ isActive }) => ['nav-link', isActive ? 'nav-link-active' : ''].filter(Boolean).join(' ')}
                >
                  {item.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      <div className="main-column">
        <header className="topbar">
          <LiveIndicator mode={mode} />
          {lastError && mode === 'offline' && (
            <span className="topbar-error" title={lastError}>
              Server unreachable
            </span>
          )}
          <div className="topbar-right">
            <ThemeToggle />
            <span className="topbar-user" title={username ?? undefined}>
              {username}
            </span>
            <button type="button" className="btn btn-ghost btn-sm" onClick={onLogout} title="Log out">
              Log out
            </button>
          </div>
        </header>
        <main className="content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
