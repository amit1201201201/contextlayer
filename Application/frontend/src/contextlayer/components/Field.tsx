import {
  createContext,
  forwardRef,
  useCallback,
  useContext,
  useId,
  useRef,
  useState,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from 'react'
import { cx, TONE } from './ui'

/**
 * Form primitives.
 *
 * `Field` owns the wiring nobody remembers to do by hand: the label's `for`,
 * the hint and error hung off `aria-describedby`, and `aria-invalid` on the
 * control. Every input in the product goes through it, which is why the
 * validation state is announced rather than merely coloured — a red border is
 * not a message, and a form that only fails in colour fails silently for a
 * meaningful slice of the people using it.
 *
 * Validation is inline and at the field. A form that collects six mistakes and
 * reports them in a banner at the top has made the person do the diffing.
 */

interface FieldCtx {
  id: string
  describedBy?: string
  invalid: boolean
  disabled?: boolean
}

const FieldContext = createContext<FieldCtx | null>(null)

/** Wires a control into its surrounding <Field>. Safe to call unwrapped. */
interface Wiring {
  id?: string
  'aria-describedby'?: string
  'aria-invalid'?: true
  disabled?: boolean
}

function useFieldWiring(own: { id?: string; 'aria-describedby'?: string; disabled?: boolean }): Wiring {
  const ctx = useContext(FieldContext)
  if (!ctx) return { id: own.id, 'aria-describedby': own['aria-describedby'], disabled: own.disabled }
  return {
    id: own.id ?? ctx.id,
    'aria-describedby': [ctx.describedBy, own['aria-describedby']].filter(Boolean).join(' ') || undefined,
    'aria-invalid': ctx.invalid ? (true as const) : undefined,
    disabled: own.disabled ?? ctx.disabled,
  }
}

export interface FieldProps {
  label: ReactNode
  /** Quiet guidance. Always rendered — hints that appear only on error arrive late. */
  hint?: ReactNode
  /** A sentence. `'Required'` is not a sentence; `'Enter a scope path'` is. */
  error?: ReactNode
  required?: boolean
  /** Marks the field optional instead. Pick one convention per form and hold it. */
  optional?: boolean
  /** A control that belongs to the label row — "Generate", "Test connection". */
  action?: ReactNode
  disabled?: boolean
  className?: string
  children: ReactNode
}

export function Field({
  label,
  hint,
  error,
  required,
  optional,
  action,
  disabled,
  className,
  children,
}: FieldProps) {
  const auto = useId()
  const id = `f${auto}`
  const hintId = hint ? `${id}-hint` : undefined
  const errId = error ? `${id}-err` : undefined
  const describedBy = [hintId, errId].filter(Boolean).join(' ') || undefined

  return (
    <FieldContext.Provider value={{ id, describedBy, invalid: Boolean(error), disabled }}>
      <div className={cx('min-w-0', className)}>
        <div className="mb-1.5 flex items-baseline justify-between gap-3">
          <label htmlFor={id} className="field-label">
            {label}
            {required && (
              <span className="ml-1 text-brand-600" aria-hidden="true">
                *
              </span>
            )}
            {optional && <span className="ml-1.5 font-normal text-ink-400">optional</span>}
          </label>
          {action && <div className="shrink-0">{action}</div>}
        </div>
        {children}
        {hint && !error && (
          <p id={hintId} className="field-hint mt-1.5">
            {hint}
          </p>
        )}
        {error && (
          <p id={errId} className="field-error mt-1.5" role="alert">
            <svg viewBox="0 0 12 12" fill="none" className="mt-[2px] h-3 w-3 shrink-0" aria-hidden="true">
              <circle cx="6" cy="6" r="5" stroke="currentColor" strokeWidth="1.4" />
              <path d="M6 3.3v3.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
              <circle cx="6" cy="8.4" r="0.7" fill="currentColor" />
            </svg>
            <span>{error}</span>
          </p>
        )}
      </div>
    </FieldContext.Provider>
  )
}

/** A titled cluster of fields. A <fieldset>, so screen readers get the grouping. */
export function FieldGroup({
  title,
  description,
  columns = 1,
  children,
  className,
}: {
  title?: ReactNode
  description?: ReactNode
  columns?: 1 | 2 | 3
  children: ReactNode
  className?: string
}) {
  const grid = columns === 3 ? 'sm:grid-cols-3' : columns === 2 ? 'sm:grid-cols-2' : ''
  return (
    <fieldset className={cx('min-w-0', className)}>
      {title && (
        <legend className="mb-1 text-[12.5px] font-semibold tracking-tight text-ink-900">{title}</legend>
      )}
      {description && <p className="mb-3 max-w-reading text-[12px] leading-relaxed text-ink-400">{description}</p>}
      <div className={cx('grid gap-x-5 gap-y-4', grid)}>{children}</div>
    </fieldset>
  )
}

// ---------------------------------------------------------------------------
//  Input · Textarea · Select
// ---------------------------------------------------------------------------
export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { mono?: boolean }>(
  function Input({ className, mono, ...rest }, ref) {
    const wired = useFieldWiring(rest)
    return <input ref={ref} {...rest} {...wired} className={cx('field-input', mono && 'font-mono text-[12.5px]', className)} />
  },
)

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement> & { mono?: boolean }>(
  function Textarea({ className, mono, rows = 4, ...rest }, ref) {
    const wired = useFieldWiring(rest)
    return (
      <textarea
        ref={ref}
        rows={rows}
        {...rest}
        {...wired}
        className={cx('field-input resize-y leading-relaxed', mono && 'font-mono text-[12.5px]', className)}
      />
    )
  },
)

/**
 * A native <select>. Custom listboxes are where keyboard support, type-ahead
 * and mobile behaviour go to be reimplemented badly; the native control gets
 * all three for free and only needs the chevron drawn.
 */
export const Select = forwardRef<
  HTMLSelectElement,
  SelectHTMLAttributes<HTMLSelectElement> & { options?: { value: string; label: string; disabled?: boolean }[] }
>(function Select({ className, options, children, ...rest }, ref) {
  const wired = useFieldWiring(rest)
  return (
    <div className="relative">
      <select ref={ref} {...rest} {...wired} className={cx('field-input appearance-none pr-8', className)}>
        {options
          ? options.map((o) => (
              <option key={o.value} value={o.value} disabled={o.disabled}>
                {o.label}
              </option>
            ))
          : children}
      </select>
      <svg
        viewBox="0 0 12 12"
        fill="none"
        aria-hidden="true"
        className="pointer-events-none absolute right-3 top-1/2 h-3 w-3 -translate-y-1/2 text-ink-400"
      >
        <path d="M3 4.8 6 7.8l3-3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </div>
  )
})

// ---------------------------------------------------------------------------
//  Toggle
// ---------------------------------------------------------------------------
export function Toggle({
  checked,
  onChange,
  label,
  description,
  disabled,
  reason,
  className,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  label?: ReactNode
  description?: ReactNode
  disabled?: boolean
  /** Why it cannot be changed. Rendered beside the control, never as a mystery. */
  reason?: string
  className?: string
}) {
  const auto = useId()
  const descId = description || reason ? `t${auto}-d` : undefined
  const blocked = disabled || Boolean(reason)

  return (
    <div className={cx('flex items-start gap-3', className)}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-disabled={blocked || undefined}
        aria-describedby={descId}
        aria-label={typeof label === 'string' ? label : undefined}
        onClick={() => !blocked && onChange(!checked)}
        className={cx(
          'relative mt-[2px] inline-flex h-[20px] w-[34px] shrink-0 items-center rounded-full transition-colors duration-150 ease-swift',
          checked ? 'bg-pwc-logo-bright' : 'bg-ink-900/[0.18]',
          blocked && 'cursor-not-allowed opacity-45',
        )}
      >
        <span
          className={cx(
            'inline-block h-[16px] w-[16px] rounded-full bg-paper shadow-card-flat transition-transform duration-150 ease-swift',
            checked ? 'translate-x-[16px]' : 'translate-x-[2px]',
          )}
        />
      </button>
      {(label || description || reason) && (
        <div className="min-w-0">
          {label && <div className="text-[13px] font-medium leading-tight text-ink-800">{label}</div>}
          <div id={descId}>
            {description && <p className="mt-0.5 text-[11.5px] leading-snug text-ink-400">{description}</p>}
            {reason && (
              <p className="mt-0.5 text-[11.5px] leading-snug" style={{ color: TONE.warn }}>
                {reason}
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  TokenInput
// ---------------------------------------------------------------------------
/**
 * Comma / Enter to commit, Backspace on an empty box to take the last one
 * back, paste splits on commas and newlines. `validate` returns an error
 * string, so a malformed scope path is refused at the moment it is typed
 * rather than at submit.
 */
export function TokenInput({
  value,
  onChange,
  placeholder,
  validate,
  max,
  disabled,
  mono = true,
  className,
}: {
  value: string[]
  onChange: (next: string[]) => void
  placeholder?: string
  validate?: (token: string) => string | undefined
  max?: number
  disabled?: boolean
  mono?: boolean
  className?: string
}) {
  const [draft, setDraft] = useState('')
  const [err, setErr] = useState<string | undefined>()
  const inputRef = useRef<HTMLInputElement>(null)
  const wired = useFieldWiring({ disabled })

  const commit = useCallback(
    (raw: string) => {
      const parts = raw
        .split(/[,\n\t]/)
        .map((p) => p.trim())
        .filter(Boolean)
      if (!parts.length) return
      const next = [...value]
      for (const p of parts) {
        if (next.includes(p)) continue
        if (max !== undefined && next.length >= max) {
          setErr(`At most ${max} may be added.`)
          break
        }
        const problem = validate?.(p)
        if (problem) {
          setErr(problem)
          continue
        }
        next.push(p)
      }
      onChange(next)
      setDraft('')
    },
    [max, onChange, validate, value],
  )

  return (
    <div className={cx('min-w-0', className)}>
      <div
        className={cx(
          'field-input flex flex-wrap items-center gap-1.5 py-1.5',
          disabled && 'cursor-not-allowed bg-paper-100',
        )}
        onClick={() => inputRef.current?.focus()}
      >
        {value.map((t) => (
          <span key={t} className="chip chip-dark gap-1">
            {t}
            {!disabled && (
              <button
                type="button"
                aria-label={`Remove ${t}`}
                onClick={(e) => {
                  e.stopPropagation()
                  onChange(value.filter((v) => v !== t))
                }}
                className="-mr-0.5 rounded p-px text-ink-400 transition-colors hover:text-danger"
              >
                <svg viewBox="0 0 12 12" fill="none" className="h-2.5 w-2.5" aria-hidden="true">
                  <path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
                </svg>
              </button>
            )}
          </span>
        ))}
        <input
          ref={inputRef}
          {...wired}
          value={draft}
          disabled={disabled}
          placeholder={value.length ? undefined : placeholder}
          onChange={(e) => {
            setDraft(e.target.value)
            setErr(undefined)
          }}
          onPaste={(e) => {
            const text = e.clipboardData.getData('text')
            if (/[,\n\t]/.test(text)) {
              e.preventDefault()
              commit(text)
            }
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ',') {
              e.preventDefault()
              commit(draft)
            } else if (e.key === 'Backspace' && !draft && value.length) {
              onChange(value.slice(0, -1))
            }
          }}
          onBlur={() => commit(draft)}
          className={cx(
            'min-w-[120px] flex-1 border-0 bg-transparent p-0 text-[13px] text-ink-900 outline-none placeholder:text-ink-300',
            mono && 'font-mono text-[12.5px]',
          )}
        />
      </div>
      {err && (
        <p className="field-error mt-1.5" role="alert">
          <span>{err}</span>
        </p>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  FileDrop
// ---------------------------------------------------------------------------
/**
 * Drop, browse or keyboard-activate. The limits are printed on the control
 * rather than discovered by having an upload rejected — a size cap you only
 * learn about after waiting for the upload is a cap that was hidden.
 */
export function FileDrop({
  onFiles,
  accept,
  multiple = true,
  maxSizeMb,
  maxCount,
  files = [],
  onRemove,
  disabled,
  hint,
  className,
}: {
  onFiles: (files: File[]) => void
  accept?: string
  multiple?: boolean
  maxSizeMb?: number
  maxCount?: number
  /** Already-accepted files, rendered as a removable list. */
  files?: File[]
  onRemove?: (file: File) => void
  disabled?: boolean
  hint?: ReactNode
  className?: string
}) {
  const [over, setOver] = useState(false)
  const [rejected, setRejected] = useState<string[]>([])
  const inputRef = useRef<HTMLInputElement>(null)

  const take = useCallback(
    (list: FileList | null) => {
      if (!list) return
      const incoming = Array.from(list)
      const bad: string[] = []
      const good: File[] = []
      for (const f of incoming) {
        if (maxSizeMb !== undefined && f.size > maxSizeMb * 1024 * 1024) {
          bad.push(`${f.name} — over ${maxSizeMb} MB`)
          continue
        }
        if (maxCount !== undefined && files.length + good.length >= maxCount) {
          bad.push(`${f.name} — over the ${maxCount} file limit`)
          continue
        }
        good.push(f)
      }
      setRejected(bad)
      if (good.length) onFiles(good)
    },
    [files.length, maxCount, maxSizeMb, onFiles],
  )

  return (
    <div className={cx('min-w-0', className)}>
      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        aria-disabled={disabled || undefined}
        onClick={() => !disabled && inputRef.current?.click()}
        onKeyDown={(e) => {
          if (disabled) return
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            inputRef.current?.click()
          }
        }}
        onDragOver={(e) => {
          e.preventDefault()
          if (!disabled) setOver(true)
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault()
          setOver(false)
          if (!disabled) take(e.dataTransfer.files)
        }}
        className={cx(
          'flex flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed px-6 py-8 text-center transition-colors duration-150 ease-swift',
          disabled
            ? 'cursor-not-allowed border-ink-900/[0.10] bg-paper-100'
            : over
              ? 'cursor-copy border-brand-500 bg-brand-50'
              : 'cursor-pointer border-ink-900/[0.16] bg-paper-50 hover:border-ink-900/30',
        )}
      >
        <svg viewBox="0 0 24 24" fill="none" className="h-6 w-6 text-ink-300" aria-hidden="true">
          <path d="M12 16V4m0 0L8 8m4-4 4 4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
        </svg>
        <div className="text-[13px] font-medium text-ink-700">
          Drop files here, or <span className="text-brand-600 underline underline-offset-2">browse</span>
        </div>
        <div className="text-[11.5px] text-ink-400">
          {[
            accept ? accept.replace(/\./g, '').toUpperCase() : null,
            maxSizeMb !== undefined ? `up to ${maxSizeMb} MB each` : null,
            maxCount !== undefined ? `${maxCount} files max` : null,
          ]
            .filter(Boolean)
            .join(' · ') || 'No limits configured'}
        </div>
        {hint && <div className="mt-0.5 text-[11.5px] text-ink-400">{hint}</div>}
        <input
          ref={inputRef}
          type="file"
          className="hidden"
          accept={accept}
          multiple={multiple}
          disabled={disabled}
          onChange={(e) => {
            take(e.target.files)
            e.target.value = ''
          }}
        />
      </div>

      {files.length > 0 && (
        <ul className="mt-2 space-y-1">
          {files.map((f) => (
            <li
              key={`${f.name}-${f.size}`}
              className="flex items-center gap-2 rounded-lg border border-ink-900/[0.07] bg-paper px-2.5 py-1.5 text-[12px]"
            >
              <span className="min-w-0 flex-1 truncate font-mono text-ink-700">{f.name}</span>
              <span className="shrink-0 text-ink-400 tabular">{(f.size / 1024).toFixed(0)} KB</span>
              {onRemove && (
                <button
                  type="button"
                  onClick={() => onRemove(f)}
                  aria-label={`Remove ${f.name}`}
                  className="shrink-0 rounded p-0.5 text-ink-400 transition-colors hover:text-danger"
                >
                  <svg viewBox="0 0 12 12" fill="none" className="h-3 w-3" aria-hidden="true">
                    <path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
                  </svg>
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {rejected.length > 0 && (
        <ul className="mt-2 space-y-0.5" role="alert">
          {rejected.map((r) => (
            <li key={r} className="field-error">
              {r}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
