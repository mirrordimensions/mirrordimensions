// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useApi } from "./api";
import { ProgressLink } from "./progress";
import { ScreenGuard } from "./ui";
import { Agents } from "./screens/Agents";
import { Commands } from "./screens/Commands";
import { CompanyScreen } from "./screens/Company";
import { ConstitutionScreen } from "./screens/Constitution";
import { Environment } from "./screens/Environment";
import { HealthScreen } from "./screens/Health";
import { Live } from "./screens/Live";
import { Onboard } from "./screens/Onboard";
import { Permissions } from "./screens/Permissions";
import { RunDetail } from "./screens/RunDetail";
import { Runs } from "./screens/Runs";
import { ScenarioEditor } from "./screens/ScenarioEditor";
import { Scenarios } from "./screens/Scenarios";
import { SystemScreen } from "./screens/System";
import { WorldAgent } from "./screens/WorldAgent";
import { WorldImport } from "./screens/WorldImport";
import { WorldProgress } from "./screens/WorldProgress";
import { WorldWizard } from "./screens/WorldWizard";
import { Worlds } from "./screens/Worlds";

export const SECTIONS: [string, string][] = [
  ["/worlds", "Worlds"],
  ["/environment", "Environment"],
  ["/agents", "Agents"],
  ["/permissions", "Permissions"],
  ["/company", "Company"],
  ["/scenarios", "Scenarios"],
  ["/constitution", "Constitution"],
  ["/runs", "Runs"],
  ["/health", "Health"],
  ["/commands", "Commands"],
];

function Title() {
  const { pathname } = useLocation();
  useEffect(() => {
    const section = SECTIONS.find(([path]) => pathname.startsWith(path));
    document.title = section ? `${section[1]} · Mirror` : "Mirror";
  }, [pathname]);
  return null;
}

function CurrentWorld() {
  const { pathname } = useLocation();
  const project = useApi<{ name: string | null; root: string }>(`/project?at=${pathname.startsWith("/worlds") ? pathname : ""}`);
  return (
    <div className="world">
      <span className="label">World</span>
      <b>{project.data?.name ?? "…"}</b>
    </div>
  );
}

type Theme = "system" | "light" | "dark";
const THEME_KEY = "mirror-theme";

/** The theme a person chose, or the system's when they chose none. Kept in this browser. */
export function storedTheme(): Theme {
  try {
    const found = window.localStorage.getItem(THEME_KEY);
    return found === "light" || found === "dark" ? found : "system";
  } catch {
    return "system";
  }
}

export function applyTheme(theme: Theme) {
  if (theme === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(storedTheme);
  const choose = (next: Theme) => {
    setTheme(next);
    applyTheme(next);
    try {
      if (next === "system") window.localStorage.removeItem(THEME_KEY);
      else window.localStorage.setItem(THEME_KEY, next);
    } catch {
      // The choice still holds for this visit.
    }
  };
  return (
    <div className="foot">
      <span className="label" id="theme-label">
        Theme
      </span>
      <div className="theme-switch" role="group" aria-labelledby="theme-label">
        {(["system", "light", "dark"] as const).map((t) => (
          <button key={t} type="button" aria-pressed={theme === t} onClick={() => choose(t)}>
            {t === "system" ? "Auto" : t === "light" ? "Light" : "Dark"}
          </button>
        ))}
      </div>
    </div>
  );
}

export function App() {
  const location = useLocation();
  return (
    <div className="shell">
      <a className="skip" href="#content">
        Skip to content
      </a>
      <Title />
      <nav className="sidebar" aria-label="Sections">
        <Link className="brand" to="/environment" aria-label="MirrorDimensions">
          <span>Mirror</span>
          <span>Dimensions</span>
        </Link>
        <CurrentWorld />
        <ProgressLink />
        {SECTIONS.map(([path, label]) => (
          <NavLink key={path} to={path}>
            {label}
          </NavLink>
        ))}
        <ThemeSwitch />
      </nav>
      <main id="content" tabIndex={-1}>
        <ScreenGuard key={location.pathname}>
          <Routes>
            <Route path="/" element={<Navigate to="/environment" replace />} />
            <Route path="/environment" element={<Environment />} />
            <Route path="/environment/systems/:appId" element={<SystemScreen />} />
            <Route path="/agents" element={<Agents />} />
            <Route path="/agents/new" element={<Onboard />} />
            <Route path="/agents/new/:name" element={<Onboard key="resume" />} />
            <Route path="/worlds" element={<Worlds />} />
            <Route path="/worlds/new" element={<WorldWizard />} />
            <Route path="/worlds/import" element={<WorldImport />} />
            <Route path="/worlds/progress" element={<WorldProgress />} />
            <Route path="/worlds/agent" element={<WorldAgent />} />
            <Route path="/permissions" element={<Permissions />} />
            <Route path="/permissions/:agent" element={<Permissions />} />
            <Route path="/company" element={<CompanyScreen />} />
            <Route path="/scenarios" element={<Scenarios />} />
            <Route path="/scenarios/new" element={<ScenarioEditor />} />
            <Route path="/scenarios/:id/edit" element={<ScenarioEditor key="edit" />} />
            <Route path="/constitution" element={<ConstitutionScreen />} />
            <Route path="/runs" element={<Runs />} />
            <Route path="/runs/:runId" element={<RunDetail />} />
            <Route path="/runs/:runId/live" element={<Live />} />
            <Route path="/health" element={<HealthScreen />} />
            <Route path="/commands" element={<Commands />} />
            <Route path="*" element={<Navigate to="/environment" replace />} />
          </Routes>
        </ScreenGuard>
      </main>
    </div>
  );
}
