import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The UI calls /api/*, which the dev server proxies to the backend (VITE_API_TARGET).
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": process.env.VITE_API_TARGET ?? "http://localhost:8000" } },
});
