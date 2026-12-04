import React from "react";
import ReactDOM from "react-dom/client";
import reportWebVitals from "./reportWebVitals";
import { I18nextProvider } from "react-i18next";
import i18n from "./i18n";
import { installSessionGuard } from "../shared/session-guard";

/* One stylesheet, one PostCSS root. `agentfabric.css` `@import`s the shared
 * PwC design system and this product's four layers in the order the cascade
 * requires; see the comment there. Importing them individually from here gave
 * each file its own PostCSS root, and Tailwind rejects a root that uses
 * `@layer` without the directives it never sees. */
import "./agentfabric.css";

/* The stamp `design/helix.css` keys every one of its rules to. Set before
 * React mounts so there is no frame of the old surface. */
document.documentElement.dataset.product = "agentfabric";

/* DECO-14 · PWC_THEME.
 *
 * Applied before React mounts, so there is no frame of the old brand colour
 * followed by a repaint. It sets ONE attribute; index.css's single
 * `:root[data-brand="pwc"]` rule asserts --brand-red.
 *
 * The convergence has landed, so `:root` itself is now the PwC palette and the
 * attribute changes nothing. It is still set: a deployment that keys anything
 * off `[data-brand="pwc"]` keeps working, and the flag stays the one place a
 * rollback would be expressed. */
import { ENABLE_PWC_THEME } from "./customization/feature-flags";
if (ENABLE_PWC_THEME) {
  document.documentElement.setAttribute("data-brand", "pwc");
}

// @ts-ignore
import App from "./customization/custom-App";



/* ================= MSAL IMPORTS ================= */
import { PublicClientApplication, EventType, AuthenticationResult  } from "@azure/msal-browser";
import { MsalProvider } from "@azure/msal-react";
import { msalConfig } from "./authConfig";

/* ================================================ */

/**
 * MSAL instance should be created outside React tree.
 * MSAL Browser v4 requires initialize() before any interaction.
 */
const msalInstance = new PublicClientApplication(msalConfig);

// Listen for login success and set account
msalInstance.addEventCallback((event) => {
  if (event.eventType === EventType.LOGIN_SUCCESS && event.payload) {
    const payload = event.payload as AuthenticationResult;
    if (payload.account) {
      msalInstance.setActiveAccount(payload.account);
    }
  }
});

/* ============== REACT ROOT ================= */

/* Signing out must not leave a signed-in page reachable by Back or Forward.
 * The browser can restore this whole document from its back/forward cache
 * without remounting React, so the route guards never re-run. See the
 * module for why it reads a cookie rather than the session store. */
installSessionGuard();

const root = ReactDOM.createRoot(
  document.getElementById("root") as HTMLElement
);

// Initialize MSAL, handle any pending redirects, then render
msalInstance
  .initialize()
  .then(() => msalInstance.handleRedirectPromise())
  .then(() => {
    // Set active account after initialization
    const accounts = msalInstance.getAllAccounts();
    if (!msalInstance.getActiveAccount() && accounts.length > 0) {
      msalInstance.setActiveAccount(accounts[0]);
    }

    root.render(
      <React.StrictMode>
        <I18nextProvider i18n={i18n}>
          <MsalProvider instance={msalInstance}>
            <App />
          </MsalProvider>
        </I18nextProvider>
      </React.StrictMode>
    );
  })
  .catch((err) => {
    console.error("[MSAL] Initialization failed:", err);
    // Render app without MSAL so the page isn't blank
    root.render(
      <React.StrictMode>
        <I18nextProvider i18n={i18n}>
          <App />
        </I18nextProvider>
      </React.StrictMode>
    );
  });

reportWebVitals();
