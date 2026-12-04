// Reports the frontend's npm packages to the platform console's Packages page (package management for every service).
//
// The frontend image only serves files, so it cannot report when it starts like the Python services do; the pipeline
// runs this after building it. It reads package.json (declared = "managed") and package-lock.json (every other hoisted
// package = "transitive") -- no install needed -- and posts to POST /platform/v1/packages/report as
// app "platform", service "frontend". Needs PLATFORM_BASE_URL and PLATFORM_SERVICE_KEY; without them it skips, and it
// never fails the build.
import { readFileSync } from "node:fs";

const here = new URL("..", import.meta.url);
const read = (file) => JSON.parse(readFileSync(new URL(file, here), "utf8"));

export function collect() {
  const pkg = read("package.json");
  const lock = read("package-lock.json");
  const declared = { ...(pkg.devDependencies || {}), ...(pkg.dependencies || {}) };
  const hoisted = new Map();
  const parents = new Map();
  for (const [path, info] of Object.entries(lock.packages || {})) {
    if (!path.startsWith("node_modules/")) continue;
    const name = info.name || path.slice(path.lastIndexOf("node_modules/") + "node_modules/".length);
    if (path === `node_modules/${name}`) hoisted.set(name, info);
    for (const dep of Object.keys({ ...(info.dependencies || {}), ...(info.optionalDependencies || {}) })) {
      if (!parents.has(dep)) parents.set(dep, []);
      parents.get(dep).push({ name, version: info.version || "unknown" });
    }
  }
  const rows = Object.entries(declared).map(([name, spec]) => ({
    name, version: hoisted.get(name)?.version || "unknown", version_spec: spec, package_type: "managed",
  }));
  for (const [name, info] of hoisted) {
    if (name in declared) continue;
    const by = parents.get(name) || [];
    rows.push({
      name, version: info.version || "unknown", version_spec: null, package_type: "transitive",
      required_by: by.length ? by.map((p) => p.name) : null, required_by_details: by.length ? by : null,
    });
  }
  return rows;
}

async function main() {
  const base = (process.env.PLATFORM_BASE_URL || "").replace(/\/+$/, "").replace(/\/platform\/v1$/, "");
  const key = (process.env.PLATFORM_SERVICE_KEY || "").trim();
  const packages = collect();
  if (!base || !key) {
    console.log(`package report skipped: PLATFORM_BASE_URL / PLATFORM_SERVICE_KEY not set (${packages.length} packages found)`);
    return;
  }
  const res = await fetch(`${base}/platform/v1/packages/report`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Service-Key": key },
    body: JSON.stringify({
      app: "platform", service_name: "frontend", packages,
      snapshot_id: process.env.PACKAGE_SNAPSHOT_ID || null,
      build_id: process.env.BUILD_BUILDID || null, commit_sha: process.env.BUILD_SOURCEVERSION || null,
    }),
  });
  console.log(`reported ${packages.length} frontend packages: ${res.status}`);
}

main().catch((err) => console.log(`package report failed (not fatal): ${err.message}`));
