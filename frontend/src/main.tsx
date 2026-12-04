import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import App from "./App";
import { SecurityBootstrapError } from "./SecurityBootstrapError";
import { initializeSecuritySession } from "./lib/api/securitySession";

const rootElement = document.getElementById("root");

if (rootElement === null) {
  throw new Error("Root element not found");
}

const root = createRoot(rootElement);

function renderApplication(): void {
  root.render(
    <StrictMode>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </StrictMode>,
  );
}

async function boot(): Promise<void> {
  try {
    await initializeSecuritySession();
    renderApplication();
  } catch {
    root.render(
      <SecurityBootstrapError
        onRetry={() => window.location.reload()}
      />,
    );
  }
}

void boot();
