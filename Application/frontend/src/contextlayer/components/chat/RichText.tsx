import { memo, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeRaw from 'rehype-raw'
import { PrismLight as Syntax } from 'react-syntax-highlighter'
import sqlLang from 'react-syntax-highlighter/dist/esm/languages/prism/sql'
import jsonLang from 'react-syntax-highlighter/dist/esm/languages/prism/json'
import pyLang from 'react-syntax-highlighter/dist/esm/languages/prism/python'
import bashLang from 'react-syntax-highlighter/dist/esm/languages/prism/bash'
import tsxLang from 'react-syntax-highlighter/dist/esm/languages/prism/tsx'
import yamlLang from 'react-syntax-highlighter/dist/esm/languages/prism/yaml'
import markupLang from 'react-syntax-highlighter/dist/esm/languages/prism/markup'
import { Check, Copy, Database } from 'lucide-react'
import { ColumnChart, HBars, DonutChart, AreaTrend } from '../charts'
import { cx } from '../ui'

/**
 * **What an assistant message is allowed to be.**
 *
 * The Playground used to print the model's answer into a single
 * `whitespace-pre-wrap` paragraph. That is not a rendering of the answer, it is
 * a rendering of the *string* — a markdown table arrived as pipes and dashes, a
 * SQL statement arrived as one grey run-on line, and a heading arrived as a
 * literal `##`. The model has been emitting structure the whole time and the
 * screen was throwing it away.
 *
 * This renders it: headings, lists, tables, links, images, block quotes,
 * highlighted code, and inline HTML. Everything below is about the two
 * questions that follow from allowing that — *is it safe?* and *does it stay
 * inside its column?*
 */

// Registered individually rather than importing `Prism`, which bundles ~300
// grammars. These six cover what a governed answer actually emits.
Syntax.registerLanguage('sql', sqlLang)
Syntax.registerLanguage('json', jsonLang)
Syntax.registerLanguage('python', pyLang)
Syntax.registerLanguage('bash', bashLang)
Syntax.registerLanguage('tsx', tsxLang)
Syntax.registerLanguage('typescript', tsxLang)
Syntax.registerLanguage('javascript', tsxLang)
Syntax.registerLanguage('yaml', yamlLang)
Syntax.registerLanguage('html', markupLang)
Syntax.registerLanguage('xml', markupLang)

const ALIAS: Record<string, string> = {
  js: 'javascript', ts: 'typescript', py: 'python', sh: 'bash', shell: 'bash',
  postgres: 'sql', postgresql: 'sql', psql: 'sql', yml: 'yaml',
}

/** A light theme keyed to the brand rather than Prism's default blues. */
const THEME: Record<string, React.CSSProperties> = {
  'code[class*="language-"]': {
    color: '#303236', fontFamily: 'var(--font-mono)', fontSize: '12.5px',
    lineHeight: 1.65, whiteSpace: 'pre', tabSize: 2,
  },
  'pre[class*="language-"]': { margin: 0, padding: 0, background: 'transparent', overflow: 'auto' },
  comment: { color: '#8B9299', fontStyle: 'italic' },
  prolog: { color: '#8B9299' },
  doctype: { color: '#8B9299' },
  cdata: { color: '#8B9299' },
  punctuation: { color: '#697079' },
  property: { color: '#C52B09' },
  tag: { color: '#C52B09' },
  boolean: { color: '#C52B09' },
  number: { color: '#B0490F' },
  constant: { color: '#B0490F' },
  symbol: { color: '#B0490F' },
  selector: { color: '#4C5056' },
  'attr-name': { color: '#B0490F' },
  string: { color: '#2F6B4F' },
  char: { color: '#2F6B4F' },
  builtin: { color: '#C52B09' },
  operator: { color: '#697079' },
  entity: { color: '#303236' },
  url: { color: '#2F6B4F' },
  atrule: { color: '#C52B09' },
  'attr-value': { color: '#2F6B4F' },
  keyword: { color: '#C52B09', fontWeight: 600 },
  function: { color: '#303236', fontWeight: 600 },
  'class-name': { color: '#303236', fontWeight: 600 },
  regex: { color: '#2F6B4F' },
  important: { color: '#C52B09', fontWeight: 700 },
  variable: { color: '#303236' },
}

// ---------------------------------------------------------------------------
/**
 * **Sanitising the parsed tree, not the source string.**
 *
 * An assistant answer is synthesised over documents this org ingested. Those
 * documents are untrusted input — the gateway already fences them for the
 * *model*, but nothing was fencing them for the *browser*. The moment raw HTML
 * is allowed through (and it must be, because HTML support was asked for), a
 * PDF containing `<img src=x onerror=...>` becomes stored XSS that fires in the
 * session of whoever opens the transcript.
 *
 * The obvious shortcut — run DOMPurify over the markdown string first — is
 * WRONG, and measurably so. DOMPurify parses its input as HTML, so it escapes
 * `>` to `&gt;`; every markdown blockquote in the answer then arrives at the
 * parser as literal text and renders as a paragraph beginning with `&gt;`. The
 * same class of damage hits `&` and any prose containing `<`.
 *
 * So the sanitising happens one stage later, on the HAST that `rehype-raw`
 * produces. By then markdown syntax has already become elements and only real
 * HTML remains to be judged — which is both safer (it sees the tree the browser
 * will build, not a string that resembles it) and lossless for markdown.
 *
 * `rehype-sanitize` would do this; it is not installed, and this is thirty
 * lines.
 */
const OK_TAGS = new Set([
  'p', 'br', 'hr', 'span', 'div', 'em', 'strong', 'b', 'i', 'u', 's', 'del', 'code', 'pre', 'kbd',
  'blockquote', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col',
  'a', 'img', 'figure', 'figcaption', 'sup', 'sub', 'mark', 'small', 'details', 'summary',
])

/** Anything not on this list is dropped WITH its subtree — a `<script>` whose
 *  children were unwrapped would put its source code into the prose. */
const DROP_WHOLE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base',
  'form', 'input', 'button', 'select', 'textarea', 'svg', 'math', 'template',
])

const OK_ATTRS = new Set([
  'href', 'src', 'alt', 'title', 'colspan', 'rowspan', 'align', 'open', 'start', 'className',
])

/** `data:` can carry an SVG with script in it, and `javascript:` needs no
 *  explanation. Anything that is not plainly a document reference is dropped. */
function safeUrl(v: unknown): boolean {
  return typeof v === 'string' && /^(?:https?:|mailto:|tel:|#|\/)/i.test(v.trim())
}

function rehypeGuard() {
  const walk = (node: any): boolean => {
    if (!node || node.type !== 'element') return true
    const tag = String(node.tagName || '').toLowerCase()
    if (DROP_WHOLE.has(tag)) return false
    if (!OK_TAGS.has(tag)) {
      // Not dangerous, just not ours — keep the words, lose the wrapper.
      node.tagName = 'span'
      node.properties = {}
    } else {
      const props = node.properties || {}
      for (const k of Object.keys(props)) {
        // `on*` covers every inline handler in one rule, which is the only
        // way to stay correct as the HTML spec adds more of them.
        if (/^on/i.test(k) || !OK_ATTRS.has(k)) delete props[k]
      }
      if ('href' in props && !safeUrl(props.href)) delete props.href
      if ('src' in props && !safeUrl(props.src)) delete props.src
      node.properties = props
    }
    if (Array.isArray(node.children)) node.children = node.children.filter(walk)
    return true
  }
  return (tree: any) => {
    if (Array.isArray(tree.children)) tree.children = tree.children.filter(walk)
  }
}

/**
 * react-markdown v8 hands its own bookkeeping to every component it renders —
 * `node`, and for list items `ordered`/`index`/`siblingCount`/`checked`.
 * Spreading those straight onto a DOM element makes React warn on every render
 * ("Received `true` for a non-boolean attribute `ordered`") and, for anything
 * it does not recognise as invalid, writes it into the HTML. Stripped once
 * here rather than remembered at nine call sites.
 */
const NOT_DOM = new Set(['node', 'ordered', 'index', 'siblingCount', 'checked', 'inline', 'isHeader', 'level'])
function dom(props: Record<string, any>) {
  const out: Record<string, any> = {}
  for (const k of Object.keys(props)) if (!NOT_DOM.has(k)) out[k] = props[k]
  return out
}

// ---------------------------------------------------------------------------
function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      className="hx-chat-copy"
      title={label}
      onClick={() => {
        navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setDone(true)
            window.setTimeout(() => setDone(false), 1400)
          })
          .catch(() => undefined)
      }}
    >
      {done ? <Check size={12} /> : <Copy size={12} />}
      <span>{done ? 'Copied' : label}</span>
    </button>
  )
}

// ---------------------------------------------------------------------------
/** A fenced block: language chip, copy, highlighted body, its own scrollport. */
function CodeBlock({ language, body }: { language: string; body: string }) {
  const lang = ALIAS[language] || language || 'text'
  return (
    <figure className="hx-code">
      <figcaption className="hx-code-bar">
        <span className="hx-code-lang">
          {lang === 'sql' && <Database size={11} />}
          {lang === 'text' ? 'code' : lang}
        </span>
        <CopyButton text={body} />
      </figcaption>
      <div className="hx-code-body">
        <Syntax language={lang} style={THEME} PreTag="div" CodeTag="code">
          {body}
        </Syntax>
      </div>
    </figure>
  )
}

// ---------------------------------------------------------------------------
/**
 * ```chart fences.
 *
 * The ask included "plots, graphs come". A model cannot be trusted to emit an
 * SVG, but it can be asked for a small JSON spec — and this product already
 * owns four brand-styled, animated chart components used on the Dashboard.
 * Reusing them means a chart in an answer looks like a chart on any other
 * screen, and adds nothing to the bundle. A malformed spec falls back to
 * showing the JSON rather than throwing away the block.
 */
function ChartBlock({ body }: { body: string }) {
  const spec = useMemo(() => {
    try {
      return JSON.parse(body)
    } catch {
      return null
    }
  }, [body])

  if (!spec || !Array.isArray(spec.data) || spec.data.length === 0) {
    return <CodeBlock language="json" body={body} />
  }
  const data = spec.data
    .map((d: any) => ({ label: String(d.label ?? d.name ?? ''), value: Number(d.value ?? d.y ?? 0) }))
    .filter((d: any) => Number.isFinite(d.value))
  if (!data.length) return <CodeBlock language="json" body={body} />

  const kind = String(spec.type || 'bar').toLowerCase()
  return (
    <figure className="hx-chartblock">
      {spec.title && <figcaption className="hx-chartblock-t">{spec.title}</figcaption>}
      {kind === 'donut' || kind === 'pie' ? (
        <DonutChart data={data} size={190} thickness={28} />
      ) : kind === 'hbar' || kind === 'horizontal' ? (
        <HBars data={data} labelWidth={150} />
      ) : kind === 'line' || kind === 'area' ? (
        <AreaTrend
          labels={data.map((d: any) => d.label)}
          series={[{ name: spec.series || 'Value', values: data.map((d: any) => d.value) }] as any}
          height={200}
        />
      ) : (
        <ColumnChart data={data} height={200} axisTitle={spec.axisTitle} />
      )}
    </figure>
  )
}

// ---------------------------------------------------------------------------
/**
 * The markdown component map.
 *
 * Every override exists for one of two reasons: the element had no styling at
 * all inside a chat bubble, or it could push the column sideways. Tables, code
 * and images are all unbounded by nature — each gets its own `overflow-x` box
 * so a 30-column result scrolls *within* the message instead of widening the
 * page. That was the rule the console harness already enforced everywhere else.
 */
const COMPONENTS = {
  h1: (p: any) => <h3 className="hx-md-h1" {...dom(p)} />,
  h2: (p: any) => <h3 className="hx-md-h2" {...dom(p)} />,
  h3: (p: any) => <h4 className="hx-md-h3" {...dom(p)} />,
  h4: (p: any) => <h5 className="hx-md-h4" {...dom(p)} />,
  h5: (p: any) => <h5 className="hx-md-h4" {...dom(p)} />,
  h6: (p: any) => <h5 className="hx-md-h4" {...dom(p)} />,
  p: (p: any) => <p className="hx-md-p" {...dom(p)} />,
  ul: (p: any) => <ul className="hx-md-ul" {...dom(p)} />,
  ol: (p: any) => <ol className="hx-md-ol" {...dom(p)} />,
  li: (p: any) => <li className="hx-md-li" {...dom(p)} />,
  blockquote: (p: any) => <blockquote className="hx-md-quote" {...dom(p)} />,
  hr: () => <hr className="hx-md-hr" />,
  strong: (p: any) => <strong className="hx-md-strong" {...dom(p)} />,

  // External by definition — an answer cites documents and systems, not this
  // app's own routes, so a new tab is right. `noreferrer` because the target is
  // reached from a page that knows which product the reader is inspecting.
  a: ({ href, children, ...rest }: any) => (
    <a className="hx-md-a" href={href} target="_blank" rel="noopener noreferrer" {...dom(rest)}>
      {children}
    </a>
  ),

  img: ({ src, alt, ...rest }: any) => (
    <img className="hx-md-img" src={src} alt={alt || ''} loading="lazy" {...dom(rest)} />
  ),

  // GFM tables. Wrapped, because the count of columns is the model's choice.
  table: (p: any) => (
    <div className="hx-md-tablewrap">
      <table className="hx-md-table" {...dom(p)} />
    </div>
  ),
  th: (p: any) => <th className="hx-md-th" {...dom(p)} />,
  td: (p: any) => <td className="hx-md-td" {...dom(p)} />,

  code: ({ inline, className, children, ...rest }: any) => {
    const body = String(children ?? '').replace(/\n$/, '')
    if (inline) {
      return (
        <code className="hx-md-code" {...dom(rest)}>
          {children}
        </code>
      )
    }
    const language = /language-(\w+)/.exec(className || '')?.[1] ?? ''
    if (language === 'chart') return <ChartBlock body={body} />
    return <CodeBlock language={language} body={body} />
  },

  // react-markdown wraps fenced blocks in <pre><code>. `CodeBlock` already
  // renders its own <figure>, so this must not add a second block box — a
  // <figure> inside a <p>-level <pre> is invalid and React warns about it.
  pre: ({ children }: any) => <>{children}</>,
}

// ---------------------------------------------------------------------------
/** Markdown → React, sanitised, brand-styled, and bounded. */
export const RichText = memo(function RichText({
  children,
  className,
}: {
  children: string
  className?: string
}) {
  return (
    <div className={cx('hx-md', className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeRaw, rehypeGuard]}
        components={COMPONENTS as any}
      >
        {children || ''}
      </ReactMarkdown>
    </div>
  )
})

// ---------------------------------------------------------------------------
/**
 * A real result set, rendered as a table rather than described as a row count.
 *
 * The route used to report "12 row(s) over 4 column(s)" and stop, while the
 * gateway had the masked rows in hand the whole time. A tester checking what a
 * consumer receives needs to see the rows — that *is* the check. The values are
 * already masked per grant before they reach here; nothing is unmasked in the
 * browser.
 */
export function ResultTable({
  columns,
  rows,
  caption,
  max = 50,
}: {
  columns: string[]
  rows: Array<Record<string, unknown>>
  caption?: string
  max?: number
}) {
  const [all, setAll] = useState(false)
  const cols = columns.length ? columns : Object.keys(rows[0] ?? {})
  const shown = all ? rows : rows.slice(0, max)

  // Right-align a column only when every value in it is a number. Mixed
  // columns stay left, because a half-aligned column is harder to read than an
  // unaligned one.
  const numeric = useMemo(
    () =>
      new Set(
        cols.filter((c) =>
          rows.length > 0 && rows.every((r) => r[c] === null || r[c] === undefined || typeof r[c] === 'number'),
        ),
      ),
    [cols, rows],
  )

  if (!cols.length || !rows.length) return null
  return (
    <figure className="hx-result">
      <figcaption className="hx-result-bar">
        <span className="hx-result-title">
          <Database size={11} /> {caption || 'Live rows'}
        </span>
        <span className="hx-result-shape">
          {rows.length} row{rows.length === 1 ? '' : 's'} · {cols.length} column
          {cols.length === 1 ? '' : 's'}
        </span>
      </figcaption>
      <div className="hx-md-tablewrap">
        <table className="hx-md-table">
          <thead>
            <tr>
              {cols.map((c) => (
                <th key={c} className={cx('hx-md-th', numeric.has(c) && 'is-num')}>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i}>
                {cols.map((c) => (
                  <td key={c} className={cx('hx-md-td', numeric.has(c) && 'is-num')}>
                    {fmtCell(r[c])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > max && (
        <button type="button" className="hx-result-more" onClick={() => setAll((v) => !v)}>
          {all ? `Show first ${max}` : `Show all ${rows.length} rows`}
        </button>
      )}
    </figure>
  )
}

/** `null` is a value in a result set and must not render as an empty cell —
 *  an empty cell reads as "blank string", which is a different fact. */
function fmtCell(v: unknown) {
  if (v === null || v === undefined) return <span className="hx-null">null</span>
  if (typeof v === 'number') return new Intl.NumberFormat('en-IN').format(v)
  if (typeof v === 'boolean') return String(v)
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}
