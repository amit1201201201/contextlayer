import { ASSETS } from '../../design/assets'

/**
 * The empty-state illustration on Products.
 *
 * A MASK, NOT AN `<img>`, and that is the whole design of this component.
 *
 * The source file carries its own orange gradient — deep at one edge, almost
 * yellow at the other. Dropped in as an image it would be the one element on
 * the page painting its own colour, drifting from `--o` as the palette moves
 * and staying exactly as bright after the theme flips to dark. Used as a mask,
 * only the artwork's ALPHA is kept and the colour comes from `currentColor`, so
 * the mark is the same flat brand orange as everything around it and follows
 * the theme for free.
 *
 * The trade is deliberate: the gradient is lost. That is what "in the same
 * orange" asks for.
 *
 * `-webkit-` first and unprefixed second — Safari still needs the prefix, and
 * the unprefixed property must come after so it wins wherever both are
 * understood.
 */
export function ContextMark({ size = 52 }: { size?: number }) {
  const url = `url(${ASSETS.emptyProduct.src})`
  return (
    <span
      aria-hidden="true"
      style={{
        display: 'block',
        width: size,
        height: size,
        backgroundColor: 'currentColor',
        WebkitMaskImage: url,
        maskImage: url,
        WebkitMaskRepeat: 'no-repeat',
        maskRepeat: 'no-repeat',
        WebkitMaskPosition: 'center',
        maskPosition: 'center',
        // `contain`, so the whole illustration fits whatever square it is given
        // rather than being cropped by a `cover` that assumes the art is square.
        WebkitMaskSize: 'contain',
        maskSize: 'contain',
      }}
    />
  )
}
