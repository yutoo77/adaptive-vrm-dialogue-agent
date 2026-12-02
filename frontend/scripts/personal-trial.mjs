import process from "node:process";
import { setTimeout as delay } from "node:timers/promises";
import { createServer } from "vite";

const port = Number(process.env["ADAPTIVE_TRIAL_WEB_PORT"]);
if (port !== 15329 && port !== 15278) throw new Error("Invalid Adaptive trial port.");
const core = port === 15329 ? "http://127.0.0.1:18329" : "http://127.0.0.1:18278";
const token = process.env["ADAPTIVE_CORE_WEB_TOKEN"];
if (core !== process.env["BACKEND_PROXY_TARGET"] || !token || !/^[A-Za-z0-9_-]{32,128}$/u.test(token)) {
  throw new Error("Invalid Adaptive trial Core configuration.");
}
const deadline = Date.now() + 45_000;
for (;;) {
  const ready = await globalThis.fetch(core + "/api/health", {
    headers: { authorization: `Bearer ${token}` }, signal: globalThis.AbortSignal.timeout(1200),
  }).then((response) => response.ok, () => false);
  if (ready) break;
  if (Date.now() >= deadline) throw new Error("Adaptive trial Core did not start.");
  await delay(250);
}
const vite = await createServer({
  server: { host: "127.0.0.1", port, strictPort: true, watch: null, hmr: false, ws: false },
  cacheDir: `node_modules/.vite-personal-trial-${port}`,
});
await vite.listen();
