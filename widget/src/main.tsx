/* Usage: <script src="https://your-service/widget.js" data-project="demo" data-title="Ask our data"></script>
   With data-mode="page" it fills the page instead of adding a button in the corner. */
import { useState } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { Api } from "./api";
import css from "./style.css";

const script = document.currentScript as HTMLScriptElement;
const { project = "", title = "Ask your data", mode } = script.dataset;
const asPage = mode === "page";
const api = new Api(new URL(script.src).origin);

function Corner() {
  const [open, setOpen] = useState(false);
  if (open) return <App api={api} project={project} title={title} onClose={() => setOpen(false)} />;
  return (
    <button className="primary launcher" onClick={() => setOpen(true)}>
      {title}
    </button>
  );
}

function start() {
  const host = document.createElement("div");
  // In a shadow root, so that the styles of the page and of the widget do not mix.
  const root = host.attachShadow({ mode: "open" });
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(css);
  root.adoptedStyleSheets = [sheet];
  const container = document.createElement("div");
  container.className = asPage ? "page" : "corner";
  root.append(container);
  document.body.append(host);

  const fromAddress = new URLSearchParams(location.search).get("project") ?? "";
  createRoot(container).render(
    asPage ? <App api={api} project={project || fromAddress} title={title} /> : <Corner />,
  );
}

if (document.body) start();
else addEventListener("DOMContentLoaded", start);
