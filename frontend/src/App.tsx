import { useEffect, useRef, useState } from "react"

import { AskError, askQuestion } from "./api"
import { filingIndexUrl } from "./filing"
import type { AnswerStatus, AskResponse, Citation, Claim } from "./types"

export const EXAMPLES = [
  "What is the expense ratio of AGTHX?",
  "What does EUPAC invest in?",
  "Compare the Class A and Class C shares of Growth Fund of America.",
  "Which is better, VFIAX or FXAIX?",
]

const STATUS_LABEL: Record<AnswerStatus, string> = {
  answered: "Answered",
  answered_fallback: "Model unavailable: showing cited facts only",
  insufficient_evidence: "Insufficient evidence",
  declined: "Recommendation declined; facts shown",
}

const PREVIEW = 240

interface Mark {
  number: number
  citation: Citation
}

function numbered(claims: Claim[]): { claims: { claim: Claim; marks: Mark[] }[]; sources: Mark[] } {
  const sources: Mark[] = []
  const marked = claims.map((claim) => ({
    claim,
    marks: claim.citations.map((citation) => {
      const mark = { number: sources.length + 1, citation }
      sources.push(mark)
      return mark
    }),
  }))
  return { claims: marked, sources }
}

function G3Detail({ gate }: { gate: AskResponse["gates"]["g3"] }) {
  if (!gate || gate.mode === "off") return "G3 off"
  const drops = gate.drops ?? []
  return (
    <>
      kept {gate.kept}, dropped {gate.dropped}
      {drops.length > 0 ? (
        <ul>
          {drops.map((drop, index) => (
            <li key={index}>{drop.reason}</li>
          ))}
        </ul>
      ) : null}
    </>
  )
}

function filedLabel(filed: string | null | undefined): string | null {
  if (!filed) return null
  return `Filed ${filed.slice(0, 10)}`
}

function PassageText({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const long = text.length > PREVIEW
  const shown = !long || open ? text : `${text.slice(0, PREVIEW)}…`
  return (
    <>
      <p className="passage">{shown}</p>
      {long ? (
        <button type="button" className="text-button" onClick={() => setOpen((value) => !value)}>
          {open ? "Show less" : "Show full passage"}
        </button>
      ) : null}
    </>
  )
}

function FilingLink({ citation }: { citation: Citation }) {
  if (!citation.accession) return null
  const url = filingIndexUrl(citation.cik, citation.accession)
  const filed = filedLabel(citation.filed)
  return (
    <p className="meta">
      {filed ? <span>{filed}</span> : null}
      {url ? (
        <a href={url}>
          SEC filing {citation.accession}
          {citation.fund ? ` for ${citation.fund}` : ""}
        </a>
      ) : (
        <span>{citation.accession}</span>
      )}
    </p>
  )
}

function Source({ mark }: { mark: Mark }) {
  const { citation, number } = mark
  if (citation.type === "passage") {
    return (
      <li value={number}>
        <p>{[citation.fund, citation.section].filter(Boolean).join(" · ")}</p>
        <PassageText text={citation.text || citation.snippet || ""} />
        <FilingLink citation={citation} />
      </li>
    )
  }
  const line = [citation.fund, citation.class_name, citation.ticker, citation.value]
    .filter(Boolean)
    .join(" · ")
  return (
    <li value={number}>
      <p>{line}</p>
      <FilingLink citation={citation} />
    </li>
  )
}

function kindLabel(kind: string): string | null {
  if (kind === "correction") return "Correction"
  if (kind === "confirmation") return "Confirmed"
  return null
}

function seconds(total: number | undefined): string {
  if (total == null) return "—"
  return (total / 1000).toFixed(1)
}

function Details({ result }: { result: AskResponse }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="details">
      <button
        type="button"
        aria-expanded={open}
        aria-controls="answer-details"
        onClick={() => setOpen((value) => !value)}
      >
        Details
      </button>
      <div id="answer-details" hidden={!open}>
        <dl>
          <div>
            <dt>Route</dt>
            <dd>{result.route}</dd>
          </div>
          <div>
            <dt>G1</dt>
            <dd>
              kept {result.gates.g1.kept}, dropped {result.gates.g1.dropped}
            </dd>
          </div>
          <div>
            <dt>G2</dt>
            <dd>
              kept {result.gates.g2.kept}, dropped {result.gates.g2.dropped}
            </dd>
          </div>
          <div>
            <dt>G3</dt>
            <dd>
              <G3Detail gate={result.gates.g3} />
            </dd>
          </div>
          <div>
            <dt>G4</dt>
            <dd>
              {result.gates.g4.pass ? "pass" : "fail"}
              {result.gates.g4.reason ? ` — ${result.gates.g4.reason}` : ""}
            </dd>
          </div>
          <div>
            <dt>Time</dt>
            <dd>{seconds(result.timings_ms.total)} seconds</dd>
          </div>
          <div>
            <dt>Model</dt>
            <dd>{result.model}</dd>
          </div>
          <div>
            <dt>Prompt version</dt>
            <dd>{result.prompt_version}</dd>
          </div>
        </dl>
      </div>
    </div>
  )
}

export default function App() {
  const [question, setQuestion] = useState("")
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<number | null | "network">(null)
  const [errorDetail, setErrorDetail] = useState<string | null>(null)
  const [result, setResult] = useState<AskResponse | null>(null)
  const [recent, setRecent] = useState<string[]>([])
  const answerHeading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    answerHeading.current?.focus()
  }, [result])

  async function submit(text: string) {
    const asked = text.trim()
    if (!asked || loading) return
    setQuestion(asked.slice(0, 500))
    setLoading(true)
    setError(null)
    setErrorDetail(null)
    setResult(null)
    try {
      const body = await askQuestion(asked)
      setResult(body)
      setRecent((current) => [asked, ...current.filter((item) => item !== asked)].slice(0, 5))
    } catch (caught) {
      if (caught instanceof AskError) {
        setError(caught.status ?? "network")
        setErrorDetail(caught.detail)
      } else {
        setError("network")
      }
    } finally {
      setLoading(false)
    }
  }

  const view = result ? numbered(result.claims) : null

  return (
    <div className="page">
      <header>
        <div className="header-row">
          <h1>FundRAG</h1>
          <a className="about-link" href="/project/">
            About this project
          </a>
        </div>
        <p>Answers about mutual fund fees, returns and risks, cited to SEC filings.</p>
      </header>

      <main>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            void submit(question)
          }}
        >
          <label htmlFor="question">Question</label>
          <textarea
            id="question"
            name="question"
            maxLength={500}
            rows={3}
            value={question}
            disabled={loading}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault()
                event.currentTarget.form?.requestSubmit()
              }
            }}
          />
          <button type="submit" disabled={loading || question.trim().length === 0}>
            {loading ? "Checking filings..." : "Ask"}
          </button>
        </form>

        {recent.length > 0 ? (
          <section className="recent" aria-label="Recent">
            <h2>Recent</h2>
            <ul>
              {recent.map((item) => (
                <li key={item}>
                  <button type="button" disabled={loading} onClick={() => void submit(item)}>
                    {item}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section className="examples" aria-label="Example questions">
          <h2>Example questions</h2>
          <ul>
            {EXAMPLES.map((example) => (
              <li key={example}>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => {
                    setQuestion(example)
                    void submit(example)
                  }}
                >
                  {example}
                </button>
              </li>
            ))}
          </ul>
        </section>

        {error != null ? (
          <p className="error" role="alert">
            {error === "network"
              ? "Could not reach the API."
              : error === 503
                ? errorDetail || "The fund database is temporarily unavailable. Please try again."
                : `The request failed (HTTP ${error}).`}
          </p>
        ) : null}

        {result && view ? (
          <article className="answer" aria-live="polite">
            <h2 ref={answerHeading} tabIndex={-1}>
              Answer
            </h2>
            <p className={`badge ${result.status}`}>{STATUS_LABEL[result.status]}</p>
            {view.claims.length === 0 ? <p>{result.answer}</p> : null}
            {view.claims.map(({ claim, marks }) => {
              const label = kindLabel(claim.kind)
              return (
                <div key={`${claim.kind}-${claim.text}`} className={claim.kind === "correction" ? "correction" : undefined}>
                  {label ? <p className="kind">{label}</p> : null}
                  <p>
                    {claim.text}{" "}
                    {marks.map((mark) => (
                      <sup key={mark.number}>[{mark.number}]</sup>
                    ))}
                  </p>
                </div>
              )
            })}
            {view.sources.length > 0 ? (
              <section>
                <h2>Sources</h2>
                <ol className="sources">
                  {view.sources.map((mark) => (
                    <Source key={mark.number} mark={mark} />
                  ))}
                </ol>
              </section>
            ) : null}
            <Details result={result} />
          </article>
        ) : null}
      </main>

      <footer>
        <p>Past performance does not guarantee future results. Not investment advice.</p>
      </footer>
    </div>
  )
}
