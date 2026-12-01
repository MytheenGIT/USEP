import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";
import "./styles/layout.css";
import "./styles/assistant.css";

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
