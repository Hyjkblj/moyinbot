import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      "/api": process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8000"
    },
    watch: {
      // Atomic-write editors stage changes in a sibling ".<name>.<pid>.<uuid>.tmpdir".
      // Windows keeps that directory locked while the rename is in flight, and the
      // node fs watcher throws EBUSY on the dot-directory itself. Ignoring it by glob
      // alone leaves the watcher attaching before the pattern applies, so polling is
      // enabled as well: it never takes a per-file watch handle on the staging dir.
      ignored: [
        "**/.*.tmpdir*",
        "**/.*.tmpdir*/**",
        "**/*.tmp",
        "**/.tmp-chrome-cdp",
        "**/.tmp-chrome-cdp/**",
        "**/.tmp-chrome-probe",
        "**/.tmp-chrome-probe/**",
      ],
      usePolling: true,
      interval: 300,
    }
  }
});
