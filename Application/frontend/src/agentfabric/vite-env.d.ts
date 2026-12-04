/// <reference types="vite/client" />
/// <reference types="vite-plugin-svgr/client" />

declare module "*.svg" {
  const content: string;
  export default content;
}

/** Substituted at build time from package.json by `define` in vite.config.ts. */
declare const __APP_VERSION__: string;
