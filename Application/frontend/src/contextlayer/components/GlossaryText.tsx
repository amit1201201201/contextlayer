import { useMemo } from 'react'
import { Link, useOutletContext } from 'react-router-dom'

import { api, useApi } from '../lib/api'

/**
 * Area 5 — the glossary woven in, not shelved. Wrap any prose in
 * <GlossaryText> and every defined term (or synonym) becomes a subtle chip:
 * hover shows the definition, click lands on the term's
 * permanent address. The term list is the product's own resolved layer — a
 * chip can never cite a definition retrieval would not serve.
 */
interface Term {
  path: string
  title: string
  description?: string | null
}

export function useGlossary(productId?: string, lakeId?: string) {
  const { data } = useApi<any>(
    () => (productId ? api.productConcepts(productId) : Promise.resolve(null)),
    [productId],
  )
  return useMemo(() => {
    const terms: Term[] = (data?.concepts ?? []).filter(
      (c: any) => c.type === 'Glossary Term' || c.node_type === 'Glossary Term',
    )
    return terms
  }, [data])
}

export function GlossaryText({ text }: { text: string }) {
  const { lakeId, productId } = useOutletContext<{ lakeId: string; productId?: string }>()
  const terms = useGlossary(productId, lakeId)

  const parts = useMemo(() => {
    if (!terms.length || !text) return [text]
    // Longest-first so 'Restricted Drug' wins over 'Drug'. Word-bounded,
    // case-insensitive, first occurrence only per term — chips annotate,
    // they must not turn prose into confetti.
    const sorted = [...terms].sort((a, b) => b.title.length - a.title.length)
    let segments: Array<string | Term> = [text]
    for (const t of sorted) {
      const re = new RegExp(`\\b(${t.title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})\\b`, 'i')
      segments = segments.flatMap((seg) => {
        if (typeof seg !== 'string') return [seg]
        const m = seg.match(re)
        if (!m || m.index === undefined) return [seg]
        return [seg.slice(0, m.index), t, seg.slice(m.index + m[0].length)]
      })
    }
    return segments
  }, [text, terms])

  return (
    <>
      {parts.map((p, i) =>
        typeof p === 'string' ? (
          <span key={i}>{p}</span>
        ) : (
          <Link
            key={i}
            to={productId ? `/products/${productId}/concepts/${p.path}` : `/lakes/${lakeId}/concepts/${p.path}`}
            title={p.description ?? 'Glossary term'}
            className="rounded-md border-b border-dashed border-[#B03E02]/50 px-0.5 text-inherit transition hover:bg-pwc-logo-bright/[0.06] hover:text-link"
          >
            {p.title}
          </Link>
        ),
      )}
    </>
  )
}
