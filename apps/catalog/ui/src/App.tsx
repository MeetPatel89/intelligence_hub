import { useState } from "react";
import { useApp } from "./state";
import { LoadState, Page, Toast } from "./ui";
import { Header } from "./shell/Header";
import { Sidebar } from "./shell/Sidebar";
import { RightPanel } from "./panels";
import { Studio } from "./studio/Studio";
import { Home } from "./pages/Home";
import { ModelView } from "./pages/ModelView";
import { Datasets } from "./pages/Datasets";
import { DatasetEditor } from "./pages/DatasetEditor";

import { Verify } from "./pages/Verify";
import { ChangeSets, ChangeSetReview } from "./pages/ChangeSets";
import { IssuesPage } from "./pages/IssuesPage";
import { Technical } from "./pages/Technical";
import { DomainPage } from "./pages/DomainPage";
import { ObjectsPage } from "./pages/Objects";
import { Runs } from "./pages/Runs";

function RoutePage() {
  const { route, user, domain } = useApp();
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
    case "verify":
      // A new persona or domain starts a new conversation: answers and traces belong to who asked and where.
      return <Verify key={`${user.name}:${user.role}:${domain}`} />;
    case "changesets":
      return route.parts[1] ? <ChangeSetReview id={route.parts[1]} /> : <ChangeSets />;
    case "issues":
      return <IssuesPage />;
    case "technical":
      return <Technical />;
    case "runs":
      return <Runs />;
    default:
      return <Home />;
  }
}

export default function App() {
  const { toasts, model } = useApp();
  const [navigationOpen, setNavigationOpen] = useState(false);
  const closeNavigation = () => {
    if (navigationOpen) {
      setNavigationOpen(false);
      document.getElementById("navigation-toggle")?.focus();
    }
  };
  return <div className="app">
    <Header navigationOpen={navigationOpen} onToggleNavigation={() => setNavigationOpen(open => !open)} />
    <Sidebar open={navigationOpen} onClose={closeNavigation} />
    <div className="workspace">
      <main className="main">{model ? <RoutePage /> : <Page><LoadState /></Page>}</main>
      <RightPanel />
    </div>
    <div className="toasts">{toasts.map(t => <Toast key={t.id} error={t.kind === "err"}
      action={t.action && <button type="button" onClick={t.action.run}>{t.action.label}</button>}>{t.msg}</Toast>)}</div>
  </div>;
}
