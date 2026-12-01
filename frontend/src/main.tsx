import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { installNavigationGuard } from './navigation';
import "./styles.css";
// Register before React effects attach route listeners. A rejected history move
// must be stopped before any page can unmount and discard its editable draft.
const removeNavigationGuard = installNavigationGuard();
if (import.meta.hot) import.meta.hot.dispose(removeNavigationGuard);
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
