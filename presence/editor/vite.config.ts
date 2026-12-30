// @lovable.dev/vite-tanstack-config already includes the following — do NOT add them manually
// or the app will break with duplicate plugins:
//   - TanStack devtools (dev-only, first), tanstackStart, viteReact, tailwindcss, tsConfigPaths,
//     nitro (build-only using cloudflare as a default target), VITE_* env injection, @ path alias,
//     React/TanStack dedupe, error logger plugins, and sandbox detection (port/host/strictPort).
// Never set ssr.external or resolve.external: the Worker has no runtime module resolution, so
// the build fails. Never add compression (compressPublicAssets, vite-plugin-compression):
// hosting already compresses at the edge.
// You can pass additional config via defineConfig({ vite: { ... }, etc... }) if needed.
import { defineConfig } from "@lovable.dev/vite-tanstack-config";

export default defineConfig({
  // The editor is served by the FastAPI presence service under /editor,
  // so all built assets use that base path.
  vite: {
    // Build with base "/": vite preview (used by the prerenderer) cannot serve
    // "/editor" without a trailing slash, so a "/editor/" base deadlocks the SPA
    // shell prerender. Emitted URLs are rewritten to "/editor/..." when the
    // static files are copied into presence/web/editor.
    base: "/",
    build: {
      // Keep every font as a same-origin file: CSP font-src is 'self' only.
      assetsInlineLimit: 0,
    },
  },
  tanstackStart: {
    // Redirect TanStack Start's bundled server entry to src/server.ts (our SSR error wrapper).
    // nitro/vite builds from this
    server: { entry: "server" },
    // Keep the app's own /editor route at the same URL: TanStack basepath "/"
    // means route "/editor" is served by FastAPI at /editor.
    router: { basepath: "/" },
    // Prerender the real /editor route (not the SPA shell): the editor is
    // SSR-safe — it renders a placeholder until mount — so the emitted
    // index.html hydrates without mismatches. outputPath "/index.html"
    // writes the document to the client root, where FastAPI serves it
    // for /editor.
    pages: [
      {
        path: "/editor",
        prerender: {
          enabled: true,
          outputPath: "/index.html",
          crawlLinks: false,
          retryCount: 0,
        },
      },
    ],
    prerender: {
      enabled: true,
      crawlLinks: false,
      // Only the explicit /editor page: "/" is a client-side redirect and
      // must not race it for the same index.html output.
      autoStaticPathsDiscovery: false,
    },
    sitemap: { enabled: false },
  },
});
