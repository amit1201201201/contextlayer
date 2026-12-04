/**
 * Logos for the model providers this platform can register.
 *
 * Source: github.com/glincker/thesvg (MIT). Downloaded, not hotlinked — same
 * reasoning as the connector logos next door.
 *
 * **Every mark here is dark-on-transparent**, chosen by reading its fills
 * rather than trusting the filename. In that repo `default.svg` for OpenAI and
 * Anthropic is a WHITE mark, which is invisible on the white plate these
 * render on; `light.svg` — meaning "for light backgrounds" — is the one that
 * shows. Getting that backwards produces a plate that looks empty and a
 * provider that looks unconfigured.
 *
 * A provider with no logo returns `undefined` and the caller draws a glyph. An
 * OpenAI-compatible endpoint is genuinely not a brand: vLLM, Ollama, Together
 * and a private deployment all arrive under that one key, and stamping any
 * vendor's mark on it would be a claim about somebody's infrastructure.
 */
import anthropic from './anthropic.svg'
import azure_openai from './azure_openai.svg'
import cohere from './cohere.svg'
import google from './google.svg'
import groq from './groq.svg'
import meta from './meta.svg'
import mistral from './mistral.svg'
import openai from './openai.svg'

const LOGOS: Record<string, string> = {
  openai,
  anthropic,
  google,
  azure_openai,
  groq,
  mistral,
  cohere,
  meta,
  // Spellings the registry has used, or is likely to.
  gemini: google,
  google_gemini: google,
  azure: azure_openai,
  azureopenai: azure_openai,
  'azure-openai': azure_openai,
  mistralai: mistral,
  llama: meta,
  // No OpenRouter mark in this set, so `providerLogo` returns
  // undefined and the caller draws its glyph -- which is the
  // documented behaviour above, not an oversight. It must NOT fall
  // back to OpenAI's logo: the wire is OpenAI's, the service is not.
}

export function providerLogo(provider?: string | null): string | undefined {
  if (!provider) return undefined
  return LOGOS[String(provider).toLowerCase().replace(/[\s-]+/g, '_')]
}

const LABELS: Record<string, string> = {
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  google: 'Google Gemini',
  azure_openai: 'Azure OpenAI',
  groq: 'Groq',
  mistral: 'Mistral',
  cohere: 'Cohere',
  meta: 'Meta',
  openrouter: 'OpenRouter',
  openai_compatible: 'OpenAI-compatible',
}

export function providerLabel(provider?: string | null): string {
  if (!provider) return '—'
  const k = String(provider).toLowerCase().replace(/[\s-]+/g, '_')
  return LABELS[k] ?? provider
}
