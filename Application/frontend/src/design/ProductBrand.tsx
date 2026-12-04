/**
 * The canonical PwC + product-name lockup, shared by all three surfaces.
 *
 * TWO ELEMENTS ONLY: the PwC wordmark, then the product name across the
 * clear-space rule. There is deliberately no per-product symbol.
 *
 * There used to be one — a hand-drawn 40-grid SVG per product (crossing orbits
 * for AgentHelix, a nested diamond for Context Helix, a three-node network for
 * Agent Fabric). It was invented here, it is not in any brand pack, and it put
 * a second mark next to a protected one, which is the thing a wordmark's clear
 * space exists to prevent. The products carry their own artwork where artwork
 * belongs; a 28px glyph beside "pwc" is not that place.
 *
 * The real Context Helix mark still exists as a file — see
 * `brand-assets-backup/README.md` for which PNGs have the name baked into the
 * pixels and which are wordless.
 */
import { ASSETS } from './assets'

export type ProductBrandName = 'agenthelix' | 'contexthelix' | 'agentfabric'

const names: Record<ProductBrandName, { first: string; second: string; separator: string }> = {
  agenthelix: { first: 'Agent', second: 'Helix', separator: '' },
  contexthelix: { first: 'Context', second: 'Helix', separator: ' ' },
  agentfabric: { first: 'Agent', second: 'Fabric', separator: ' ' },
}

export function ProductBrand({ product, size = 'compact', tone = 'default', collapsed = false, className = '' }: {
  product: ProductBrandName
  size?: 'compact' | 'standard'
  tone?: 'default' | 'inverse'
  collapsed?: boolean
  className?: string
}) {
  const name = names[product]
  const accessibleName = `${name.first}${name.separator}${name.second}`
  return (
    <span
      className={`product-lockup product-lockup--${size}${tone === 'inverse' ? ' product-lockup--inverse' : ''}${collapsed ? ' product-lockup--collapsed' : ''}${className ? ` ${className}` : ''}`}
      aria-label={collapsed ? 'PwC' : `PwC ${accessibleName}`}
    >
      <img
        src={tone === 'inverse' ? ASSETS.pwcWordmarkWhite.src : ASSETS.pwcWordmark.src}
        alt=""
        className="product-lockup__pwc"
      />
      {!collapsed && <span className="product-lockup__product" aria-hidden="true">
        <span className="product-lockup__name">
          <span>{name.first}{name.separator}</span>
          <span className="product-lockup__name-accent">{name.second}</span>
        </span>
      </span>}
    </span>
  )
}
