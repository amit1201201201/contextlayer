import * as React from 'react'
import { Slot } from '@radix-ui/react-slot'
import { cva, type VariantProps } from 'class-variance-authority'
import { cx } from './ui'

/**
 * The shell's own Button — the shadcn shape (a Radix `Slot` plus
 * `class-variance-authority` variants), skinned in the auth pages' language
 * rather than agentfabric's.
 *
 * Deliberately not a re-export of `agentfabric/components/ui/button.tsx`: that
 * one title-cases its children and reads CSS variables agentfabric's own
 * layout defines (`--button-primary`, `--accent`…), which this app's stylesheet
 * never sets. `ui.tsx`'s closing comment explains the same boundary for the
 * heavier primitives it used to re-export — this file draws it for Button too.
 * Radix and CVA themselves are plain, app-agnostic packages, so using them
 * here does not cross that line.
 */
const buttonVariants = cva(
  'flex w-full items-center justify-center gap-2.5 font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-50',
  {
    variants: {
      variant: {
        // The submit button's own treatment: solid brand orange, black text —
        // `hover:brightness-105` rather than a darker orange, because the mark
        // colour has no darker step in the palette that still reads as "it".
        solid: 'bg-pwc-logo-bright px-6 py-3 text-[13.5px] text-black hover:brightness-105',
        // The Azure SSO button's treatment: a quiet outline, not a second
        // brand-coloured action — two orange buttons on one screen would each
        // dilute the other's claim to being the primary one.
        outline:
          'border border-ink-900/20 bg-white px-6 py-[13px] text-[14px] text-ink-900 hover:border-ink-900/40 hover:bg-ink-900/[0.02]',
      },
    },
    defaultVariants: {
      variant: 'solid',
    },
  },
)

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  /** Render the child element instead of a `<button>` — same escape hatch shadcn's Button gives. */
  asChild?: boolean
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, asChild = false, type = 'button', ...props }, ref) => {
    const Comp = asChild ? Slot : 'button'
    return (
      <Comp
        ref={ref}
        {...(asChild ? {} : { type })}
        className={cx(buttonVariants({ variant }), className)}
        {...props}
      />
    )
  },
)
Button.displayName = 'Button'
