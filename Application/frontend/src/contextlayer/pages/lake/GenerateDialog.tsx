import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  Database,
  FileText,
  Loader2,
  Sparkles,
  TriangleAlert,
  X,
} from 'lucide-react'

import { useNavigate } from 'react-router-dom'

import { api, uploadFiles, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'

/**
 * Generate the context product — one action, not eleven.
 *
 * **What this replaces.** Producing a first draft used to be: adopt an ontology
 * pack, choose a method, open a thread, write a brief, wait for questions,
 * answer them, draft a plan, read the plan, approve the plan, execute it,
 * settle every identity question one card at a time, resume, then index. Eleven
 * deliberate acts, each with its own screen, before anybody saw a single
 * concept. That is a defensible design for a governance tool and an indefensible
 * one for a person who has three databases and a folder of policies.
 *
 * **What it does not give up.** The pipeline underneath is the same governed
 * one, and the covenant is unchanged: nothing is auto-applied, and identity
 * questions are still settled by a human. The difference is that they arrive as
 * ONE reviewable pack at the moment they exist, instead of as a checkpoint the
 * user had to go looking for — and the agent does every step around them.
 *
 * So the honest description is: the machine does the work, and stops exactly
 * once, at the only question it is not entitled to answer.
 */

type Phase =
  | 'idle'
  | 'planning'
  | 'compiling'
  | 'questions'
  | 'settling'
  | 'rendering'
  | 'indexing'
  | 'done'
  //: The compile is still running and this dialog stopped waiting. NOT a
  //: result — the previous version had no such state, so a run that outlasted
  //: the poll budget fell through to `done` and reported a success it had not
  //: observed.
  | 'still-running'
  | 'failed'

const STEPS: Array<{ key: Phase; label: string }> = [
  { key: 'planning', label: 'Reading the sources and drafting a plan' },
  // Names the SLOW part. This step reads every source's values to find
  // columns that identify the same thing under different words, which is
  // roughly two minutes on a large estate -- and a label that mentions only
  // "extracting structure" is why the first version of that read was reported
  // as a hang. The log beneath names each table as it goes.
  { key: 'compiling', label: 'Extracting structure and comparing sources by value' },
  { key: 'questions', label: 'Settling what only a person may settle' },
  { key: 'rendering', label: 'Rendering the knowledge bundle' },
  // NO 'modelling' STEP. Generate stopped running the ontology engine when
  // meaning moved to its own tab, and this list was not updated with it -- so
  // the dialog drew a stage that `setPhase` never sets, which can therefore
  // never start and never finish. A step that greys out and is skipped is
  // worse than no step: it reads as work that failed silently.
  //
  // Modelling the business happens on the Semantic Model tab, and the
  // completion screen below says so by name.
  { key: 'indexing', label: 'Indexing for retrieval' },
]

export function GenerateDialog({
  lakeId,
  productId,
  sources,
  documents = 0,
  method = 'okf_files',
  onClose,
  onDone,
}: {
  lakeId: string
  productId?: string
  sources: Array<{
    id: string
    name: string
    objects?: number
    /** Tables and views. Reported by the API from the discovered object kinds. */
    tabular_objects?: number
    /** Everything else, with containers expanded to the files they hold. */
    document_objects?: number
    connector_kind?: string
  }>
  documents?: number
  /** Accepted and no longer rendered. It named the compilation method in the
   *  footer — `Method: okf files` — which is a build-time implementation
   *  detail, not something the person pressing Generate chooses or acts on.
   *  Kept so the call sites still typecheck. */
  method?: string
  onClose: () => void
  onDone?: () => void
}) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [error, setError] = useState<HelixError | null>(null)
  const [log, setLog] = useState<string[]>([])

  // Keep the newest line in view. Without this the panel silently stops at
  // whatever fits, which is indistinguishable from the run stopping.
  const logRef = useRef<HTMLPreElement | null>(null)
  useEffect(() => {
    const el = logRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [log])
  const [questions, setQuestions] = useState<any[]>([])
  const [typing, setTyping] = useState(false)
  const [freeText, setFreeText] = useState('')
  const [reading, setReading] = useState(false)
  // WHICH QUESTIONS ARE ALREADY ANSWERED, by group key.
  //
  // Bulk was the only option, so eight distinct questions -- some 100%, some
  // "few values, thin evidence" -- had to receive one answer. That is not a
  // shortcut, it is a different decision from the one being asked. Bulk stays
  // for the case where a reviewer genuinely means it; per-question is the
  // default because each carries different evidence.
  const [settledKeys, setSettledKeys] = useState<Set<string>>(new Set())
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [typingKey, setTypingKey] = useState<string | null>(null)
  const [rowText, setRowText] = useState('')
  const [rowReadings, setRowReadings] = useState<Record<string, string>>({})

  const [readings, setReadings] = useState<
    { action: string; why: string; interpreted: boolean }[]
  >([])
  const [result, setResult] = useState<{ concepts?: number; edges?: number; embedded?: number
     //: Why nothing was indexed, when that is the case. Carried so the
     //: completion screen can say it instead of printing a bare 0.
     indexNote?: string | null }>({})
  /** Proposals waiting in the Studio. Deliberately NOT auto-accepted. */
  const navigate = useNavigate()
  const base = productId ? `/products/${productId}` : `/lakes/${lakeId}`
  const fileInput = useRef<HTMLInputElement | null>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadNote, setUploadNote] = useState<string | null>(null)
  const jobRef = useRef<string | null>(null)

  /**
   * Databases and document folders are DIFFERENT INPUTS and the dialog was
   * treating them as one. A Files source with six policies was counted into
   * "15 objects discovered" and then the panel below said "Knowledge files:
   * none connected" — both statements about the same six documents, and one of
   * them wrong. The connector kind is the discriminator the API already gives.
   */
  /* SPLIT ON WHAT WAS DISCOVERED, NOT ON THE CONNECTOR KIND.
   *
   * `connector_kind !== 'files'` is a guess about the connector rather than a
   * fact about what it found, and it was wrong for every storage connector
   * except the one it was written for. An Azure Blob container of six policy
   * PDFs landed under "2 database(s) · 16 table(s) discovered" while the panel
   * directly below said "Knowledge files: none connected" — the same six
   * documents, described twice on one screen, one of them wrong. Exactly the
   * bug the comment above records being fixed for `files`, recurring in every
   * sibling connector.
   *
   * The API now reports the breakdown, from the discovered object kinds, so
   * this reads a fact: tables and views on one side, everything else — with
   * containers expanded to the files inside them — on the other. A source can
   * appear in both when it genuinely holds both, which is honest rather than a
   * rounding error. */
  const dataSources = useMemo(
    () => sources.filter((s) => (s.tabular_objects ?? (s.connector_kind !== 'files' ? s.objects : 0) ?? 0) > 0),
    [sources],
  )
  const fileSources = useMemo(
    () => sources.filter((s) => (s.document_objects ?? (s.connector_kind === 'files' ? s.objects : 0) ?? 0) > 0),
    [sources],
  )
  const assetCount = useMemo(
    () => dataSources.reduce((n, s) => n + (s.tabular_objects ?? s.objects ?? 0), 0),
    [dataSources],
  )
  const docCount = useMemo(
    () => fileSources.reduce((n, s) => n + (s.document_objects ?? s.objects ?? 0), 0) || documents,
    [fileSources, documents],
  )
  const say = (m: string) => setLog((l) => [...l, m])

  /** The distinct questions, collapsed — the same shape the checkpoint uses. */
  const distinct = useMemo(() => {
    const m = new Map<string, { key: string; left: string; right: string; ids: string[]; action: string }>()
    questions.forEach((q) => {
      const key = `${q.proposed_action}|${q.left_ref}|${q.right_ref}`
      const g = m.get(key)
      if (g) g.ids.push(q.id)
      else
        m.set(key, {
          key,
          left: q.left_ref,
          right: q.right_ref,
          action: q.proposed_action,
          ids: [q.id],
        })
    })
    return [...m.values()]
  }, [questions])

  /**
   * Add reference material that is in nobody's connector — a domain primer, a
   * house glossary, a policy the agent should treat as ground truth.
   *
   * It goes through the SAME path a Files connection uses: the bytes are
   * uploaded to a server-side folder this org owns, and a connection is
   * registered against it. It is emphatically NOT a side door around approval —
   * a Creator-registered source is unreadable until an admin approves it, and
   * quietly bypassing that here would make the approval gate decorative for
   * anyone who found this button. So the dialog says what it has done and what
   * still has to happen.
   */
  async function addFiles(list: FileList | null) {
    if (!list || list.length === 0) return
    setUploading(true)
    setUploadNote(null)
    setError(null)
    try {
      const stored: any = await uploadFiles(Array.from(list))
      const root =
        stored?.root_path ?? stored?.rootPath ?? (Array.isArray(stored) ? stored[0]?.root_path : null)
      if (!root) throw new Error('The upload did not return a folder to read.')
      const conn: any = await api.createConnection({
        name: `Reference material — ${new Date().toISOString().slice(0, 10)}`,
        connector_kind: 'files',
        config: { root_path: root },
      } as any)
      setUploadNote(
        `${list.length} file(s) uploaded and registered as a Files source. ` +
          `A workspace admin must approve it before the agent can read it — ` +
          `then bind it to this product under Settings and run Generate again.`,
      )
      void conn
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setUploading(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function run() {
    setError(null)
    setLog([])
    try {
      // 1 · plan
      setPhase('planning')
      say('Reading the discovered schema and the connected documents…')
      const connectionIds = sources.map((s) => s.id)
      const thread: any = await api.openThread(lakeId, undefined, true, productId)
      const plan: any = await api.draftPlan(lakeId, {
        thread_id: thread.id,
        connection_ids: connectionIds,
        ...(productId ? { compile_scope: 'product', target_product_id: productId } : {}),
      })
      say(`Plan drafted — ${plan.items?.length ?? 0} item(s).`)
      await api.approvePlan(lakeId, plan.id, plan.version)
      say('Plan approved automatically. Every item is on the ledger.')

      // 2 · compile
      setPhase('compiling')
      const run: any = await api.runCompile(lakeId, {
        plan_id: plan.id,
        thread_id: thread.id,
        connection_ids: connectionIds,
        ...(productId ? { product_id: productId } : {}),
      })
      jobRef.current = run.job_id ?? run.id
      say('Compiling: EXTRACT → RECONCILE → MEDIATE → UNIFY.')

      // Poll to a terminal or blocked state, SHOWING WHAT ARRIVES.
      //
      // This read `ev.job.state` and nothing else. The events were fetched
      // every 2.5 seconds and thrown away, so the compile narrated itself into
      // a void: the log stopped at "Compiling: EXTRACT → RECONCILE → MEDIATE →
      // UNIFY" and never moved again, while the server was emitting a line per
      // table. A phase that now takes two minutes reading values looked
      // exactly like a hang, and the fix for the silence had been to make the
      // server say MORE -- into a listener that was discarding all of it.
      //
      // `after_seq` matters too: without it every poll refetches the whole
      // history, so the same lines would repeat forever once they were shown.
      // A WALL-CLOCK DEADLINE, AND RUNNING OUT OF IT IS NOT A RESULT.
      //
      // This was `i < 240` at 2.5s — 600 seconds. RECONCILE measures
      // cross-source overlaps with real SQL over real values, and on a lake of
      // any size that alone can run longer than the whole budget: the run that
      // exposed this reached MEDIATE at 636s, thirty-six seconds after the
      // browser gave up. The loop then exited with `state` still 'running' and
      // the code CARRIED ON — past the blocked check, into `finish()`, to a
      // screen that said "Your product is built" about a compile that was
      // paused waiting for eight answers.
      //
      // So the budget is now generous enough for the work, and — the part that
      // actually matters — exhausting it reports that the run is still going.
      // `finish()` is unreachable without a terminal state.
      const TERMINAL = ['completed', 'done', 'blocked', 'failed', 'dead']
      const DEADLINE_MS = 45 * 60 * 1000
      const startedAt = Date.now()
      let state = run.state
      let seq = 0
      while (!TERMINAL.includes(state) && Date.now() - startedAt < DEADLINE_MS) {
        await new Promise((r) => setTimeout(r, 2500))
        const ev: any = await api.jobEventsPolled(jobRef.current!, seq).catch(() => null)
        for (const e of ev?.events ?? []) {
          seq = Math.max(seq, e.seq ?? seq)
          if (e.message) say(e.message)
        }
        state = ev?.job?.state ?? state
      }

      if (!TERMINAL.includes(state)) {
        say(
          'Still compiling after 45 minutes. The run continues on the server — ' +
            'this dialog has stopped following it.',
        )
        setPhase('still-running')
        return
      }

      if (state === 'blocked') {
        const c: any = await api.openConflicts(lakeId, productId)
        const open = (c.proposals ?? []).filter((p: any) => !p.decided)
        setQuestions(open)
        setPhase('questions')
        say(`Paused: ${open.length} identity question(s) need a person.`)
        return
      }
      if (['failed', 'dead'].includes(state)) throw new Error('The compile failed.')

      await finish()
    } catch (e) {
      setError(e as HelixError)
      setPhase('failed')
    }
  }

  /** Everything after the questions are settled. */
  async function finish() {
    try {
      setPhase('rendering')
      say('Rendering the knowledge bundle from the committed concepts…')

      // THE RENDER'S REFUSAL IS AN ANSWER, NOT A NUISANCE.
      //
      // `.catch(() => null)` here is how a blocked run reached the success
      // screen. The server refuses to render while identity questions are open
      // — correctly, because a bundle built over unsettled merges asserts
      // things nobody approved, and that bundle leaves the building. The 409
      // says exactly that, and it was being discarded, leaving `edges` at its
      // default 0 and the reader with "0 relationships" as the only evidence
      // that anything had gone wrong.
      //
      // Open questions therefore route to the questions phase: the dialog
      // corrects itself even when the poll above missed the blocked state.
      let rendered: any = null
      try {
        rendered = await api.renderProjection(lakeId, productId)
      } catch (err) {
        const code = (err as any)?.code ?? ''
        const open = await api.openConflicts(lakeId, productId).catch(() => null)
        const unanswered = (open?.proposals ?? []).filter((q: any) => !q.decided)
        if (unanswered.length) {
          setQuestions(unanswered)
          setPhase('questions')
          say(
            `Nothing was rendered: ${unanswered.length} identity question(s) are ` +
              'still open. They are below.',
          )
          return
        }
        // Anything else is a real failure and is shown as one.
        throw err
      }
      say(`Bundle rendered — ${rendered.concepts} concepts, ${rendered.relationships} relationships.`)
      setResult((r) => ({ ...r, concepts: rendered.concepts, edges: rendered.relationships }))

      // NO ONTOLOGY SYNTHESIS HERE. Generate compiles the estate: it gives
      // you the SHAPE of the data -- tables, columns, documents, the keys
      // between them. Modelling the business is a separate decision made on
      // the Semantic Model tab, by someone who then reviews what came back.
      //
      // It used to run here as a last step, which is why finishing Generate
      // announced "40 rules" and "78 proposals to review" to someone who had
      // asked for a compile and made no such request. Two stages that each
      // produced meaning also meant two answers to "what does this business
      // look like", generated minutes apart from the same sources and not
      // guaranteed to agree.

      setPhase('indexing')
      say('Indexing so the product can be asked questions by meaning…')
      const idx: any = await api.runIndexEmbed(lakeId, productId).catch(() => null)
      if (idx?.embedded !== undefined) {
        // THE REASON, WHEN THERE IS ONE. The route answers 200 with
        // `ok: false` and an explanation — most often "No model is bound to the
        // index.embed slot" — and only `embedded` was read. So the screen said
        // "0 items are indexed" and dropped the sentence that says why, and
        // what it costs: retrieval falls back to lexical, which still works and
        // still cites, but a question phrased in different words from the
        // concept will not find it.
        say(
          idx.ok === false && idx.error
            ? `Not indexed — ${idx.error}${idx.remediation ? ` ${idx.remediation}` : ''}`
            : `${idx.embedded} embedded.`,
        )
        setResult((r) => ({
          ...r, embedded: idx.embedded, indexNote: idx.ok === false ? idx.error : null,
        }))
      }

      setPhase('done')
      // NOT onDone() here. The parent refetches on it, and refetching under a
      // dialog somebody is still reading is how the completion screen got
      // thrown away. It fires on dismissal instead — see `dismiss()`.
    } catch (e) {
      setError(e as HelixError)
      setPhase('failed')
    }
  }

  /** Every question that still needs an answer. */
  const unsettled = useMemo(
    () => distinct.filter((g) => !settledKeys.has(g.key)),
    [distinct, settledKeys],
  )

  /**
   * Record one question's answer, and resume ONLY when none are left.
   *
   * The resume is what makes this a checkpoint rather than a form: the compile
   * is blocked at MEDIATE and UNIFY refuses while any proposal on the layer is
   * open, so resuming with seven of eight answered would fail further down
   * with an error nowhere near the question that caused it.
   */
  async function settleOne(g: { key: string; ids: string[]; left: string; right: string; action?: string }, decision: string) {
    setBusyKey(g.key + decision)
    setError(null)
    try {
      await api.decideReconciliationMany(lakeId, {
        proposal_ids: g.ids,
        decision,
        reason: `Answered individually during Generate: ${g.left} ↔ ${g.right}.`,
      })
      const next = new Set(settledKeys)
      next.add(g.key)
      setSettledKeys(next)
      say(`${g.left} ↔ ${g.right} — ${decision.replace(/_/g, ' ')}.`)
      if (next.size >= distinct.length) await resumeAndFinish()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusyKey(null)
    }
  }

  /** One question, answered in the reviewer's own words. */
  async function answerOne(g: { key: string; ids: string[]; left: string; right: string }) {
    const words = rowText.trim()
    if (!words) return
    setBusyKey(g.key + 'words')
    setError(null)
    try {
      let parked = false
      let action = ''
      for (const id of g.ids) {
        const r = await api.answerProposal(id, {
          answer: words,
          question: `${g.left} ↔ ${g.right}`,
          surface: 'compose',
        })
        action = r.action
        if (r.action === 'park') parked = true
      }
      setRowReadings((prev) => ({ ...prev, [g.key]: action }))

      // PARKED IS NOT SETTLED. Resuming past a question nobody answered is
      // what UNIFY refuses further down, with an error nowhere near here.
      if (parked) {
        say(`${g.left} ↔ ${g.right} — parked: that answer did not settle it.`)
        return
      }
      const next = new Set(settledKeys)
      next.add(g.key)
      setSettledKeys(next)
      setTypingKey(null)
      setRowText('')
      say(`${g.left} ↔ ${g.right} — read as “${action.replace(/_/g, ' ')}”.`)
      if (next.size >= distinct.length) await resumeAndFinish()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusyKey(null)
    }
  }

  /** Shared by every path that answers the last open question. */
  async function resumeAndFinish() {
    setPhase('settling')
    if (jobRef.current) {
      try {
        await api.resumeCompileRun(jobRef.current)
        say('Run resumed past the checkpoint.')
      } catch (e) {
        setError(e as HelixError)
        setPhase('failed')
        say('Your decisions were saved, but the run could not be resumed.')
        return
      }
    }
    await finish()
  }

  /** Affirm every remaining question with ITS OWN recommendation.
   *
   * Not `settleAll('accept_synonym')`: the remaining questions need not share a
   * kind. An identity question recommends `map` (canonical concept + `same_as`
   * bridges) and a synonymy question recommends `accept_synonym` (one
   * `synonym_of` edge). Sending one literal for all of them silently answered
   * some of the questions with a decision nobody chose.
   */
  const affirmAll = () => settleAll(null)

  async function settleAll(decision: string | null) {
    setPhase('settling')
    setError(null)
    try {
      // THE REMAINING ones. Re-deciding a question the reviewer already
      // answered individually would overwrite their answer with the bulk one,
      // which is the opposite of what "answer the rest together" says.
      const ids = unsettled.flatMap((g) => g.ids)
      if (ids.length === 0) return

      // `decision === null` means "affirm each question with ITS OWN
      // recommendation", which is what the affirm button means and what a
      // single literal could not express: the remaining questions need not
      // share a kind. An identity question recommends `map` — a canonical
      // concept above both namespaces, bridged with `same_as` — while a
      // synonymy question recommends `accept_synonym`, one `synonym_of` edge
      // and no canonical entity. Sending one literal for all of them answered
      // some of them with a decision nobody chose.
      const batches = new Map<string, string[]>()
      if (decision === null) {
        unsettled.forEach((g) => {
          batches.set(g.action, [...(batches.get(g.action) ?? []), ...g.ids])
        })
      } else {
        batches.set(decision, ids)
      }

      for (const [action, batchIds] of batches) {
        if (!batchIds.length) continue
        await api.decideReconciliationMany(lakeId, {
          proposal_ids: batchIds,
          decision: action,
          reason: `Settled together during Generate: ${batchIds.length} question(s) as ${action.replace(/_/g, ' ')}.`,
        })
      }
      setSettledKeys(new Set(distinct.map((g) => g.key)))
      const how = decision === null
        ? [...batches.keys()].map((a) => a.replace(/_/g, ' ')).join(' / ')
        : decision.replace(/_/g, ' ')
      say(`Settled ${ids.length} remaining proposal(s) as “${how}”.`)
      if (jobRef.current) {
        // THE RESUME IS NOT OPTIONAL, and its failure is not cosmetic.
        //
        // This was `.catch(() => undefined)` followed unconditionally by "Run
        // resumed past the checkpoint." So when the resume was refused — a
        // missing `compile.run` capability is the common one — the dialog said
        // it had resumed, closed, and left a job sitting in `blocked` with the
        // decision already recorded. The only way forward was a second
        // "Apply decisions" button on another tab, which is why that button
        // looks like redundant ceremony: it is the manual recovery for this
        // swallowed failure.
        //
        // Settling already succeeded at this point, so the decision is safe.
        // What the person needs to know is that the RUN did not continue.
        try {
          await api.resumeCompileRun(jobRef.current)
          say('Run resumed past the checkpoint.')
        } catch (e) {
          setError(e as HelixError)
          setPhase('failed')
          say('Your decision was saved, but the run could not be resumed.')
          return
        }
      }
      await finish()
    } catch (e) {
      setError(e as HelixError)
      setPhase('questions')
    }
  }

  /** Answer every open question in the reviewer's own words. */
  async function answerInWords() {
    const words = freeText.trim()
    if (!words) return
    setReading(true)
    setError(null)
    setReadings([])
    try {
      const out: { action: string; why: string; interpreted: boolean }[] = []
      // Only the ones still open, for the same reason as the bulk buttons.
      const remaining = questions.filter((q: any) =>
        unsettled.some((g) => g.ids.includes(q.id)),
      )
      for (const q of remaining) {
        const r = await api.answerProposal(q.id, {
          answer: words,
          question: `${q.left_ref ?? ''} ↔ ${q.right_ref ?? ''}. ${q.hypothesis ?? ''}`,
          surface: 'compose',
        })
        out.push({ action: r.action, why: r.why, interpreted: r.interpreted })
      }
      setReadings(out)

      // PARKED IS NOT SETTLED, so the run must not continue.
      //
      // A parked question is one nobody has answered yet -- that is the whole
      // point of park being first-class. Resuming here would walk the run past
      // a checkpoint that is still open, and UNIFY would refuse further down
      // with an error nowhere near the sentence that caused it. Better to say
      // it here, next to the words that were parked.
      const parked = out.filter((r) => r.action === 'park')
      if (parked.length > 0) {
        say(
          `Parked ${parked.length} question(s): that answer did not settle them. ` +
            'Say what should happen, or use one of the two buttons.',
        )
        return
      }

      // Mark them settled so the per-question list agrees with what just
      // happened -- otherwise the rows stay open beneath a run that resumed.
      setSettledKeys(new Set(distinct.map((g) => g.key)))
      setTyping(false)
      setFreeText('')
      setPhase('settling')
      say(`Read as “${out[0]?.action.replace(/_/g, ' ')}” and recorded in your words.`)

      if (jobRef.current) {
        // Same rule as `settleAll`: a refused resume is not cosmetic. The
        // decisions are already saved; what the person needs to know is that
        // the RUN did not continue.
        try {
          await api.resumeCompileRun(jobRef.current)
          say('Run resumed past the checkpoint.')
        } catch (e) {
          setError(e as HelixError)
          setPhase('failed')
          say('Your answer was saved, but the run could not be resumed.')
          return
        }
      }
      await finish()
    } catch (e) {
      setError(e as HelixError)
      setPhase('questions')
    } finally {
      setReading(false)
    }
  }

  /** Close, and only now let the parent refresh itself. */
  function dismiss(to?: string) {
    onDone?.()
    onClose()
    if (to) navigate(to)
  }

  const running = ['planning', 'compiling', 'settling', 'rendering', 'indexing'].includes(phase)
  const stepIndex = STEPS.findIndex((s) => s.key === phase)

  return (
    <div className="fixed inset-0 z-50 grid place-items-center p-4">
      <div className="absolute inset-0 bg-ink-900/30 backdrop-blur-[2px]" onClick={running ? undefined : () => dismiss()} />
      <div className="relative w-full max-w-[620px] overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay">
        <header className="flex items-start gap-3 border-b border-ink-900/[0.07] px-6 py-5">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-brand-50 text-link">
            <Sparkles size={18} />
          </span>
          <div className="min-w-0 flex-1">
            <div className="font-display text-[19px] tracking-tightest text-ink-900">
              Generate the context product
            </div>
            <p className="mt-1 text-[12.5px] leading-relaxed text-ink-600">
              The agent reads every connected source and document, builds the typed ontology,
              metrics and relationships, renders the bundle and indexes it.
            </p>
          </div>
          {!running && (
            <button onClick={() => dismiss()} className="btn btn-ghost !p-1.5">
              <X size={16} />
            </button>
          )}
        </header>

        <div className="max-h-[62vh] overflow-y-auto px-6 py-5">
          {error && <ErrorNote error={error} />}

          {phase === 'idle' && (
            <>
              <div className="space-y-2.5">
                <Row
                  n={1}
                  icon={<Database size={15} />}
                  title="Assets to scan"
                  /* "database(s)" and "table(s)" only when that is what these
                     are. With the buckets split on discovery, this row holds
                     tabular sources only — but a warehouse or a NoSQL store is
                     not a "database" to the person who connected it either, so
                     the noun follows the count rather than the connector. */
                  detail={
                    dataSources.length === 0
                      ? 'No tabular sources bound'
                      : `${dataSources.length} ${dataSources.length === 1 ? 'source' : 'sources'}` +
                        ` · ${assetCount} ${assetCount === 1 ? 'table' : 'tables'} discovered`
                  }
                  right={
                    <div className="flex flex-wrap justify-end gap-1">
                      {dataSources.slice(0, 3).map((s) => (
                        <Chip key={s.id} variant="hollow">
                          {s.name}
                        </Chip>
                      ))}
                      {dataSources.length > 3 && (
                        <Chip variant="hollow">+{dataSources.length - 3}</Chip>
                      )}
                    </div>
                  }
                />
                <Row
                  n={2}
                  icon={<FileText size={15} />}
                  title="Knowledge files"
                  optional
                  detail={
                    docCount > 0
                      ? `${docCount} document(s) — read as ground truth alongside the schema`
                      : 'None connected. Upload reference material, or add a Files source.'
                  }
                  right={
                    <div className="flex flex-wrap items-center justify-end gap-1">
                      {fileSources.slice(0, 2).map((s) => (
                        <Chip key={s.id} variant="hollow">
                          {s.name}
                        </Chip>
                      ))}
                      <button
                        type="button"
                        onClick={() => fileInput.current?.click()}
                        disabled={uploading}
                        className="rounded-lg border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] text-ink-700 transition hover:border-[#D04A02] hover:text-link disabled:opacity-50"
                      >
                        {uploading ? 'Uploading…' : '+ Add files'}
                      </button>
                    </div>
                  }
                />
              </div>
              <input
                ref={fileInput}
                type="file"
                multiple
                accept=".pdf,.docx,.doc,.xlsx,.xls,.pptx,.md,.txt,.csv"
                className="hidden"
                onChange={(e) => addFiles(e.target.files)}
              />
              {uploadNote && (
                <div className="mt-3 rounded-xl border border-ok/30 bg-ok/[0.06] px-4 py-3 text-[11.5px] leading-relaxed text-ink-700">
                  {uploadNote}
                </div>
              )}
              {/* The "It will stop once" explainer was removed on request. The
                  BEHAVIOUR is unchanged: the run still halts at the identity
                  checkpoint and asks before merging two sources, and the
                  question itself appears in this dialog when it does. */}
            </>
          )}

          {(running || phase === 'questions') && (
            <div className="space-y-2">
              {STEPS.map((s, i) => {
                const done = stepIndex > i || phase === 'done'
                const active = s.key === phase || (phase === 'settling' && s.key === 'questions')
                return (
                  <div key={s.key} className="flex items-center gap-2.5">
                    <span
                      className={cx(
                        'grid h-5 w-5 shrink-0 place-items-center rounded-full text-[10px]',
                        done
                          ? 'bg-ok/15 text-ok'
                          : active
                            ? 'bg-[#D04A02] text-white'
                            : 'bg-ink-900/[0.05] text-ink-400',
                      )}
                    >
                      {done ? <Check size={11} /> : active ? <Loader2 size={11} className="animate-spin" /> : i + 1}
                    </span>
                    <span
                      className={cx(
                        'text-[12.5px]',
                        active ? 'font-medium text-ink-900' : done ? 'text-ink-600' : 'text-ink-400',
                      )}
                    >
                      {s.label}
                    </span>
                  </div>
                )
              })}
              {/* TALLER, AND IT FOLLOWS THE NEWEST LINE.
                * At eight visible lines with no auto-scroll, a run that
                * narrates twenty shows the first eight and appears to stop —
                * the same conclusion as no streaming at all, reached a
                * different way. A log you must scroll to prove work is
                * happening is not a progress indicator. */}
              {log.length > 0 && (
                <pre
                  ref={logRef}
                  className="mt-3 max-h-56 overflow-auto rounded-lg border border-ink-900/[0.07] bg-paper p-2.5 font-mono text-[10.5px] leading-relaxed text-ink-600"
                >
                  {log.join('\n')}
                </pre>
              )}
            </div>
          )}

          {phase === 'questions' && (
            <div className="mt-4 rounded-xl border border-warn/30 bg-warn/[0.06] p-4">
              <div className="flex items-center gap-2">
                <TriangleAlert size={15} className="text-warn" />
                <span className="text-[13px] font-semibold text-ink-900">
                  {distinct.length} question{distinct.length === 1 ? '' : 's'} only you may answer
                </span>
              </div>
              <p className="mt-1 text-[11.5px] leading-relaxed text-ink-600">
                Two sources may be describing the same thing. Each carries its own evidence —
                answer them one at a time, or settle the rest together once you have read them.
              </p>

              {/* ONE DECISION PER QUESTION.
                *
                * These were answerable only as a set, so eight questions — one
                * at 100% containment, another flagged "few values, thin
                * evidence" — had to receive a single answer. That is not a
                * shortcut past the same decision, it is a DIFFERENT decision
                * from the one being asked, and the thin one is precisely where
                * a reviewer would have said something else.
                *
                * Bulk stays below, for when somebody has read them and means
                * the same thing about all of them. */}
              <ul className="mt-3 space-y-2">
                {distinct.map((g) => {
                  const q = questions.find((x: any) => x.id === g.ids[0]) as any
                  const lir = q?.left_in_right != null ? Number(q.left_in_right) : null
                  const ril = q?.right_in_left != null ? Number(q.right_in_left) : null
                  const done = settledKeys.has(g.key)
                  const reading = rowReadings[g.key]
                  return (
                    <li
                      key={g.key}
                      className={cx(
                        'rounded-lg border p-2.5 transition-colors',
                        done ? 'border-ok/30 bg-ok/[0.05]' : 'border-ink-900/[0.10] bg-paper',
                      )}
                    >
                      <div className="flex items-start gap-2">
                        {done && <Check size={13} className="mt-0.5 shrink-0 text-ok" />}
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-mono text-[11px] text-ink-700">
                            {g.left} <span className="text-ink-400">↔</span> {g.right}
                            {g.ids.length > 1 && (
                              <span className="text-ink-400"> ({g.ids.length}×)</span>
                            )}
                          </div>
                          {lir !== null && ril !== null && (
                            <div className="mt-0.5 text-[10.5px] leading-relaxed text-ink-500">
                              <span className="font-mono">
                                {q.left_column} = {q.right_column}
                              </span>{' '}
                              — {Math.round(lir * 100)}% of the left appears on the right,{' '}
                              {Math.round(ril * 100)}% the other way
                              {q.shared_distinct && ` (${q.shared_distinct} shared)`}
                              {q.low_cardinality && (
                                <span className="text-warn"> · few values, thin evidence</span>
                              )}
                            </div>
                          )}
                          {reading && (
                            <div className="mt-0.5 text-[10.5px] text-ink-500">
                              read as{' '}
                              <span className="font-mono text-ink-600">
                                {reading.replace(/_/g, ' ')}
                              </span>
                            </div>
                          )}
                        </div>
                      </div>

                      {!done && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          <button
                            // THE PROPOSAL'S OWN ACTION, not a literal.
                            //
                            // This sent `accept_synonym` for every question,
                            // whatever was being asked. For an `identity`
                            // question the recommendation is `map`, and the two
                            // write different graphs: `map` mints a canonical
                            // concept above both namespaces and bridges to it
                            // with `same_as`, while `accept_synonym` writes a
                            // single `synonym_of` edge and no canonical entity.
                            // So pressing a button labelled "Same thing" on
                            // seven identity questions merged nothing — the
                            // UNIFY phase reported "0 canonical entity(ies)".
                            // The other Compose surface already sends `action`.
                            onClick={() => settleOne(g, g.action)}
                            disabled={!!busyKey}
                            className="btn-brand rounded-md px-2.5 py-1 text-[11px] font-semibold disabled:opacity-50"
                          >
                            {busyKey === g.key + g.action ? 'Saving…' : 'Same thing'}
                          </button>
                          <button
                            onClick={() => settleOne(g, 'keep_distinct')}
                            disabled={!!busyKey}
                            className="btn btn-light !px-2.5 !py-1 !text-[11px] disabled:opacity-50"
                          >
                            {busyKey === g.key + 'keep_distinct' ? 'Saving…' : 'Keep distinct'}
                          </button>
                          <button
                            onClick={() => {
                              setTypingKey(typingKey === g.key ? null : g.key)
                              setRowText('')
                            }}
                            disabled={!!busyKey}
                            className="btn btn-light !px-2.5 !py-1 !text-[11px] disabled:opacity-50"
                          >
                            {typingKey === g.key ? 'Never mind' : 'In my own words'}
                          </button>
                        </div>
                      )}

                      {typingKey === g.key && !done && (
                        <div className="mt-2">
                          <textarea
                            value={rowText}
                            onChange={(e) => setRowText(e.target.value)}
                            rows={2}
                            autoFocus
                            placeholder="e.g. Same person, but payroll is authoritative — or: ask Priya, she owns this"
                            className="w-full resize-none rounded-md border border-ink-900/[0.12] px-2.5 py-1.5 text-[11.5px] leading-relaxed text-ink-900 outline-none focus:border-pwc-logo-bright"
                          />
                          <button
                            onClick={() => answerOne(g)}
                            disabled={!rowText.trim() || !!busyKey}
                            className="btn-brand mt-1.5 rounded-md px-2.5 py-1 text-[11px] font-semibold disabled:opacity-50"
                          >
                            {busyKey === g.key + 'words' ? 'Reading your answer…' : 'Use this answer'}
                          </button>
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>

              {/* AND THE BULK PATH, kept for when a reviewer has read them and
                * means the same thing about all of them. It names how many are
                * LEFT, so it can never be mistaken for answering one. */}
              {unsettled.length > 0 && (
                <div className="mt-3 border-t border-ink-900/[0.08] pt-3">
                  <div className="text-[11px] text-ink-500">
                    Or answer the remaining {unsettled.length} together:
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-2">
                    <button
                      onClick={() => affirmAll()}
                      disabled={!!busyKey}
                      className="btn btn-light !px-3 !py-1.5 !text-[11.5px] disabled:opacity-50"
                    >
                      All the same — merge
                    </button>
                    <button
                      onClick={() => settleAll('keep_distinct')}
                      disabled={!!busyKey}
                      className="btn btn-light !px-3 !py-1.5 !text-[11.5px] disabled:opacity-50"
                    >
                      All distinct
                    </button>
                    <button
                      onClick={() => setTyping((t) => !t)}
                      disabled={!!busyKey}
                      className="btn btn-light !px-3 !py-1.5 !text-[11.5px] disabled:opacity-50"
                    >
                      {typing ? 'Never mind' : 'Answer all in your own words'}
                    </button>
                  </div>
                </div>
              )}

              {/* THE THIRD OPTION.
                *
                * Two buttons cover the easy half. Everything a reviewer
                * actually knows -- "same person, but payroll wins", "only
                * from 2024", "ask Priya, she owns this" -- had nowhere to go,
                * so it was flattened into whichever button was nearest and
                * the knowledge was lost at the moment someone offered it.
                *
                * The sentence is read as one of the seven decisions and can
                * come back `unclear`, which parks the question rather than
                * guessing. The words are stored verbatim either way. */}
              {typing && (
                <div className="mt-3 rounded-lg border border-ink-900/[0.10] bg-paper p-3">
                  <textarea
                    value={freeText}
                    onChange={(e) => setFreeText(e.target.value)}
                    rows={2}
                    autoFocus
                    placeholder="e.g. Same person, but payroll is authoritative — or: ask Priya, she owns this"
                    className="w-full resize-none rounded-md border border-ink-900/[0.12] px-2.5 py-2 text-[12px] leading-relaxed text-ink-900 outline-none focus:border-pwc-logo-bright"
                  />
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <button
                      onClick={answerInWords}
                      disabled={!freeText.trim() || reading}
                      className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                    >
                      {reading ? 'Reading your answer…' : 'Use this answer'}
                    </button>
                    <span className="text-[11px] text-ink-500">
                      Applied to all {distinct.length} question
                      {distinct.length === 1 ? '' : 's'}, and kept word for word.
                    </span>
                  </div>
                  {readings.length > 0 && (
                    <ul className="mt-2.5 space-y-1 border-t border-ink-900/[0.07] pt-2">
                      {readings.map((r, i) => (
                        <li key={i} className="text-[11.5px] leading-relaxed">
                          <span
                            className={cx(
                              'rounded px-1.5 py-0.5 font-mono text-[10.5px]',
                              r.interpreted
                                ? 'bg-ok/15 text-ok'
                                : 'bg-warn/15 text-warn',
                            )}
                          >
                            {r.action}
                          </span>{' '}
                          <span className="text-ink-600">{r.why}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          )}

          {/* THE RUN OUTLASTED THIS DIALOG.
            *
            * Its own state, because the alternative is the bug this replaced:
            * a compile still running reported as one that had finished, with
            * zeros where its results should have been. Nothing here failed and
            * nothing is lost — the Compose tab restores the run, its narration
            * and its decide cards from the server. */}
          {phase === 'still-running' && (
            <div className="rounded-xl border border-amber-300/60 bg-amber-50 p-5 text-center">
              <Loader2 size={24} className="mx-auto animate-spin text-amber-700" />
              <div className="mt-2 text-[14px] font-semibold text-ink-900">Still compiling.</div>
              <p className="mx-auto mt-1 max-w-[52ch] text-[12px] leading-relaxed text-ink-700">
                The run is continuing on the server; this dialog has stopped
                following it. Nothing failed and nothing was lost. Close this and
                reopen Compose — the run, its narration and any questions waiting
                for you are restored from the server.
              </p>
            </div>
          )}

          {phase === 'done' && (
            <div className="rounded-xl border border-ok/30 bg-ok/[0.06] p-5 text-center">
              <Check size={26} className="mx-auto text-ok" />
              <div className="mt-2 text-[14px] font-semibold text-ink-900">Your product is built.</div>
              <p className="mx-auto mt-1 max-w-[48ch] text-[12px] leading-relaxed text-ink-600">
                {result.concepts ?? 0} concepts and {result.edges ?? 0} relationships are compiled
                and the bundle is rendered.{' '}
                {result.indexNote
                  ? 'Nothing was indexed for meaning — see below.'
                  : `${result.embedded ?? 0} items are indexed.`}{' '}
                Everything landed as <strong>drafts</strong> — read them on the Atlas before
                release.
              </p>
              {result.indexNote && (
                <p className="mx-auto mt-2 max-w-[52ch] rounded-lg bg-amber-50 px-3 py-2 text-[11.5px] leading-relaxed text-amber-900">
                  {result.indexNote} Retrieval stays lexical until a model is bound:
                  it still works and still cites, but a question phrased in
                  different words from the concept will not find it.
                </p>
              )}
              {/* NO "NEXT" PANEL. The next step is a button in this dialog's
                  own footer — "Model the business" — so the paragraph was
                  explaining a control sitting two inches below it. */}
            </div>
          )}
        </div>

        <footer className="flex items-center gap-3 border-t border-ink-900/[0.07] bg-paper-50 px-6 py-4">
          <span className="text-[11px] text-ink-500">
            {phase === 'idle'
              ? 'Typically 2-30 minutes'
              : phase === 'done'
                ? ''
                : 'Leave this open — it is running.'}
          </span>
          <div className="ml-auto flex items-center gap-2">
            {phase === 'idle' && (
              <>
                <button onClick={onClose} className="btn btn-light !px-4 !py-2 !text-[12.5px]">
                  Cancel
                </button>
                <button
                  onClick={run}
                  disabled={sources.length === 0}
                  className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50"
                >
                  Generate <ArrowRight size={13} className="ml-1 inline" />
                </button>
              </>
            )}
            {phase === 'done' && (
              <>
                {/* Two doors, not four. Atlas and Lineage were both here and
                    both are reachable from the tab strip behind this dialog;
                    what belongs in a completion footer is the NEXT STEP and the
                    thing just built, not a menu of every place to go. */}
                <button
                  onClick={() => dismiss(base + '/ontology')}
                  className="btn btn-light !px-3 !py-2 !text-[12px]"
                >
                  Model the business
                </button>
                <button
                  onClick={() => dismiss(base + '/graph')}
                  className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold"
                >
                  See the graph <ArrowRight size={13} className="ml-1 inline" />
                </button>
              </>
            )}
            {phase === 'failed' && (
              <button onClick={run} className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold">
                Try again
              </button>
            )}
          </div>
        </footer>
      </div>
    </div>
  )
}

function Row({
  n,
  icon,
  title,
  detail,
  right,
  optional,
}: {
  n: number
  icon: React.ReactNode
  title: string
  detail: string
  right?: React.ReactNode
  optional?: boolean
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.07] bg-paper px-4 py-3">
      <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-paper text-[11px] font-semibold text-ink-500 ring-1 ring-ink-900/10">
        {n}
      </span>
      <span className="text-ink-400">{icon}</span>
      <div className="min-w-[180px] flex-1">
        <div className="flex items-center gap-1.5 text-[13px] font-semibold text-ink-900">
          {title}
          {optional && <span className="text-[11px] font-normal text-ink-400">Optional</span>}
        </div>
        <div className="mt-0.5 text-[11.5px] leading-snug text-ink-500">{detail}</div>
      </div>
      {right}
    </div>
  )
}
