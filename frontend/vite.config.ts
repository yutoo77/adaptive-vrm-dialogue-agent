import { defineConfig, loadEnv, type ProxyOptions } from "vite";

// Minimal event surface for Vite's Node-side proxy (browser project has no Node globals).
type ProxyResponseEvents = {
  on(event: "proxyRes", listener: (
    response: { headers: Record<string, string | string[] | undefined> },
    request: { method?: string; url?: string },
  ) => void): void;
};

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["BACKEND_PROXY_TARGET", "ADAPTIVE_CORE_WEB_TOKEN"]);
  const backendTarget = env["BACKEND_PROXY_TARGET"] ?? "http://127.0.0.1:8000";
  const webToken = env["ADAPTIVE_CORE_WEB_TOKEN"];
  const proxy: ProxyOptions = {
    target: backendTarget,
    configure(server) {
      (server as unknown as ProxyResponseEvents).on("proxyRes", (response, request) => {
        if (request.method === "GET" && request.url === "/api/core/status") {
          // Runtime proxy policy, not a credential or a setting baked into the browser bundle.
          response.headers["x-adaptive-proxy-speech-mode"] = webToken ? "shared" : "standalone";
        }
      });
    },
  };
  if (webToken) {
    const target = new URL(backendTarget);
    if (!/^[A-Za-z0-9_-]{32,128}$/u.test(webToken) || target.protocol !== "http:"
        || target.hostname !== "127.0.0.1" || target.username || target.password
        || target.pathname !== "/" || target.search || target.hash) {
      throw new Error("Authenticated Adaptive proxy requires a local 127.0.0.1 HTTP target and a valid web token.");
    }
    // Keep the original Host and Origin: the Core validates their relationship.
    proxy.headers = { authorization: `Bearer ${webToken}` };
  }

  return {
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: true,
      proxy: {
        "/api": proxy,
      },
    },
    preview: {
      host: "127.0.0.1",
      port: 4173,
      strictPort: true,
      proxy: {
        "/api": proxy,
      },
    },
    build: {
      target: "es2022",
      // Local-only VRMs live under public/models/private and must not be copied into deployable output.
      copyPublicDir: false,
    },
  };
});
