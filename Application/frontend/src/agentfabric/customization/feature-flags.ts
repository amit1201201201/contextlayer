export const ENABLE_DARK_MODE = true;
export const ENABLE_API = true;
export const ENABLE_AGENTCORE_STORE = false;
export const ENABLE_PROFILE_ICONS = true;
export const ENABLE_SOCIAL_LINKS = true;
export const ENABLE_BRANDING = true;
export const ENABLE_MVPS = false;
export const ENABLE_CUSTOM_PARAM = false;
export const ENABLE_INTEGRATIONS = false;
export const ENABLE_AGENTCORE = false;
export const ENABLE_FILE_MANAGEMENT = true;
export const ENABLE_PUBLISH = true;
export const ENABLE_WIDGET = true;
export const ENABLE_VOICE_ASSISTANT = true;
export const ENABLE_IMAGE_ON_PLAYGROUND = false;
export const ENABLE_MCP_NOTICE = false;
export const ENABLE_KNOWLEDGE_BASES = false;
export const ENABLE_NEW_SIDEBAR = true;
export const ENABLE_OUTLOOK_CONNECTOR = true;

// DECO-14 · PWC_THEME. Off = AgentCore's own red, which is today's appearance.
//
// On, it sets data-brand="pwc" on <html>, and index.css's one override swaps
// --brand-red for color.brand.primary from the shared design tokens. That is
// the ONLY thing it changes: error states and the flow-graph node colours are
// meaning rather than branding and stay put, enforced by
// scripts/check_functional_colours.py.
export const ENABLE_PWC_THEME = false;
