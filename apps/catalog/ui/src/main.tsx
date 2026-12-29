import { DialogProvider } from "./ui/Dialog";
import React from "react";
import ReactDOM from "react-dom/client";
import "@xyflow/react/dist/style.css";
import "@fontsource-variable/inter";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";
import "./styles/layout.css";
import "./styles/features.css";
import App from "./App";
import { AppProvider } from "./state";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <DialogProvider>
      <AppProvider>
        <App />
      </AppProvider>
    </DialogProvider>
  </React.StrictMode>,
);
import "./styles/tracing.css";
