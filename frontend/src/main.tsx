import "@mantine/core/styles.css";
import "./mobile.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider, createBrowserRouter } from "react-router";
import { App } from "./App";
import { Providers, newQueryClient } from "./providers";

const root = document.getElementById("root");
if (root === null) throw new Error("missing #root element");

// A data router, so a page can block leaving with unsaved edits (WORKFLOW-EDIT-12).
const router = createBrowserRouter([{ path: "*", element: <App /> }]);

createRoot(root).render(
  <StrictMode>
    <Providers client={newQueryClient()}>
      <RouterProvider router={router} />
    </Providers>
  </StrictMode>,
);
