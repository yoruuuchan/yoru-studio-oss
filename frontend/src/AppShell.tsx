import { useState } from 'react';
import {
  Calendar,
  Folder,
  LayoutDashboard,
  Settings as SettingsIcon,
} from 'lucide-react';
import { logout } from './api';
import { navigate, useRoute } from './router';
import type { TabKey } from './router';
import FieldModePage from './FieldModePage';
import OverviewPage from './OverviewPage';
import ProjectsPage from './ProjectsPage';
import ProjectDetailPage from './ProjectDetailPage';
import ProjectGraphPage from './ProjectGraphPage';
import SubProjectPage from './SubProjectPage';
import SchedulePage from './SchedulePage';
import SettingsPage from './SettingsPage';
import ThemeToggle from './ThemeToggle';

interface TabDef {
  key: TabKey;
  label: string;
  Icon: typeof LayoutDashboard;
}

const TABS: TabDef[] = [
  { key: 'overview', label: '总览', Icon: LayoutDashboard },
  { key: 'projects', label: '项目', Icon: Folder },
  { key: 'schedule', label: '日程', Icon: Calendar },
  { key: 'settings', label: '设置', Icon: SettingsIcon },
];

interface Props {
  onLoggedOut: () => void;
}

function AppShell({ onLoggedOut }: Props) {
  // The hash is the single source of truth for which tab is active — no
  // local tab state, so browser back/forward walk the tabs for free.
  const route = useRoute();
  const active = route.tab;
  const [loggingOut, setLoggingOut] = useState(false);

  async function onLogout() {
    if (loggingOut) return;
    setLoggingOut(true);
    try {
      await logout();
    } catch {
      // Backend may already have expired the session — clear local state either way.
    }
    onLoggedOut();
  }

  return (
    <div className="shell">
      <header className="appbar">
        <div className="appbar-brand">
          <span className="brand-mark" aria-hidden="true" />
          <h1 className="appbar-title">yoru·studio</h1>
        </div>
        <div className="appbar-actions">
          <ThemeToggle />
          <button
            type="button"
            className="btn link"
            onClick={onLogout}
            disabled={loggingOut}
          >
            {loggingOut ? '退出中' : '退出登录'}
          </button>
        </div>
      </header>

      {/* Desktop-only: left navigation rail. Same tab list as the bottom
          bar; CSS hides one or the other at the 980px breakpoint. */}
      <nav className="sidenav" aria-label="桌面主导航">
        {TABS.map(({ key, label, Icon }) => (
          <button
            key={key}
            type="button"
            className={`sidenav-item${active === key ? ' active' : ''}`}
            aria-current={active === key ? 'page' : undefined}
            onClick={() => navigate({ tab: key })}
          >
            <Icon aria-hidden="true" />
            <span>{label}</span>
          </button>
        ))}
      </nav>

      <main className="main">
        {active === 'overview' ? (
          <OverviewPage />
        ) : active === 'projects' ? (
          route.motherId !== undefined && route.subId !== undefined ? (
            // 现场模式 renders inside the shell like every other route — the
            // bottom tab bar is how she leaves it.
            route.fieldMode ? (
              <FieldModePage
                key={`${route.motherId}:${route.subId}`}
                motherId={route.motherId}
                subId={route.subId}
              />
            ) : (
              <SubProjectPage motherId={route.motherId} subId={route.subId} />
            )
          ) : route.motherId !== undefined ? (
            route.projectView === 'graph' ? (
              <ProjectGraphPage motherId={route.motherId} />
            ) : (
              <ProjectDetailPage motherId={route.motherId} />
            )
          ) : (
            <ProjectsPage />
          )
        ) : active === 'schedule' ? (
          <SchedulePage />
        ) : (
          <SettingsPage />
        )}
      </main>

      {/* Mobile-only: floating glass tab bar. Hidden on desktop. */}
      <nav className="tabbar" aria-label="移动端主导航">
        {TABS.map(({ key, label, Icon }) => (
          <button
            key={key}
            type="button"
            className={`tab${active === key ? ' active' : ''}`}
            aria-current={active === key ? 'page' : undefined}
            onClick={() => navigate({ tab: key })}
          >
            <Icon aria-hidden="true" />
            <span>{label}</span>
          </button>
        ))}
      </nav>
    </div>
  );
}

export default AppShell;
