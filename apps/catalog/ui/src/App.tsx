import { useEffect, useState } from "react";
import { useApp } from "./state";
import { LoadState, Page, Toast } from "./ui";
import { Header } from "./shell/Header";
import { Sidebar } from "./shell/Sidebar";
import { RightPanel } from "./panels";
import { Studio } from "./studio/Studio";
import { StudioNavigation } from "./studio/Navigation";
import { Home } from "./pages/Home";
import { ModelView } from "./pages/ModelView";
import { Datasets } from "./pages/Datasets";
import { DatasetEditor } from "./pages/DatasetEditor";

import { Ask } from "./pages/Ask";
import { ChangeSets, ChangeSetReview } from "./pages/ChangeSets";
import { IssuesPage } from "./pages/IssuesPage";
import { Technical } from "./pages/Technical";
import { DomainPage } from "./pages/DomainPage";
import { ObjectsPage } from "./pages/Objects";
import { Runs } from "./pages/Runs";
import { AssetsPage } from "./pages/Assets";
import { InvestigationsPage } from "./pages/Investigations";
import { DictionaryPage } from "./pages/dictionary/Import";

function RoutePage() {
  const { route } = useApp();
  switch (route.page) {
    case "studio":
      return <Studio />;
    case "domain":
      return <DomainPage />;
    case "model":
      return <ModelView />;
    case "datasets":
      return route.parts[1]
        ? <DatasetEditor id={route.parts[1]} tab={route.query.get("tab") || "Overview"} />
        : <Datasets />;
    case "relationships":
    case "metrics":
    case "values":
    case "queries":
      return <ObjectsPage key={route.page} page={route.page} />;
    case "ask":
      return <Ask />;
    case "investigations":
      return <InvestigationsPage />;
    case "changesets":
      return route.parts[1] ? <ChangeSetReview key={route.parts[1]} id={route.parts[1]} /> : <ChangeSets />;
    case "issues":
      return <IssuesPage />;
    case "technical":
      // What tables published together made is an import's page, shown where the tables were picked.
      return route.parts[1] === "published" && route.parts[2] ? <DictionaryPage /> : <Technical />;
    case "assets":
      return <AssetsPage />;
    case "runs":
      return <Runs />;
    case "dictionary":
      return <DictionaryPage />;
    default:
      return <Home />;
  }
}

const SIDEBAR_KEY = "catalog.sidebarCollapsed";
const mobileNavigation = window.matchMedia("(max-width: 56.25em)");

function readSidebarPreference() {
  try { return localStorage.getItem(SIDEBAR_KEY) === "true"; }
  catch { return false; }
}

export default function App() {
  const { toasts, model } = useApp();
  const [preferCollapsed, setPreferCollapsed] = useState(readSidebarPreference);
  const [mobile, setMobile] = useState(mobileNavigation.matches);
  const [navigationOpen, setNavigationOpen] = useState(false);
  const collapsed = !mobile && preferCollapsed;
  const toggleSidebar = () => {
    setPreferCollapsed(!preferCollapsed);
    try { localStorage.setItem(SIDEBAR_KEY, String(!preferCollapsed)); }
    catch { /* Keep the preference for this visit. */ }
  };
  // A mobile drawer always starts closed and never overwrites the desktop preference.
  useEffect(() => {
    const changeLayout = () => {
      setMobile(mobileNavigation.matches);
      setNavigationOpen(false);
    };
    mobileNavigation.addEventListener("change", changeLayout);
    return () => mobileNavigation.removeEventListener("change", changeLayout);
  }, []);
  const closeNavigation = () => {
    if (navigationOpen) {
      setNavigationOpen(false);
      document.getElementById("navigation-toggle")?.focus();
    }
  };
  return <div className={collapsed ? "app sidebar-collapsed" : "app"}>
    <Header navigationOpen={navigationOpen} onToggleNavigation={() => setNavigationOpen(open => !open)} />
    <Sidebar open={navigationOpen} onClose={closeNavigation} collapsed={collapsed} onToggle={mobile ? undefined : toggleSidebar} />
    <div className="workspace">
      <main className="main">{model ? <StudioNavigation><RoutePage /></StudioNavigation> : <Page><LoadState /></Page>}</main>
      <RightPanel />
    </div>
    <div className="toasts">{toasts.map(t => <Toast key={t.id} error={t.kind === "err"}
      action={t.action && <button type="button" onClick={t.action.run}>{t.action.label}</button>}>{t.msg}</Toast>)}</div>
  </div>;
}
