import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The Python server answers / with index.html and /static/<name> with every other built file,
// so the build is one flat folder and every URL in it starts with /static/.
export default defineConfig({
  plugins: [react()],
  base: "/static/",
  build: { outDir: "../src/cartcheck/static", emptyOutDir: true, assetsDir: "" },
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
});
