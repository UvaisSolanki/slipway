import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 }, // the content security policy does not allow data: fonts
  // `npm run dev` against a running platform
  server: { proxy: { "/api": { target: "http://slipway.localhost", changeOrigin: true, headers: { origin: "http://slipway.localhost" } } } },
});
