export type AnswerStatus =
  | "answered"
  | "answered_fallback"
  | "insufficient_evidence"
  | "declined"

export interface Citation {
  type: "fact" | "passage"
  fund?: string | null
  class_name?: string | null
  ticker?: string | null
  value?: string | null
  section?: string | null
  text?: string | null
  snippet?: string | null
  accession?: string | null
  filed?: string | null
  cik?: string | null
}

export interface Claim {
  text: string
  kind: string
  citations: Citation[]
}

export interface AskResponse {
  status: AnswerStatus
  route: string
  answer: string
  claims: Claim[]
  gates: {
    g1: { kept: number; dropped: number }
    g2: { kept: number; dropped: number }
    g3?: {
      mode?: string
      kept: number
      dropped: number
      drops?: { reason?: string }[]
    }
    g4: { pass: boolean; reason: string }
  }
  timings_ms: { total?: number }
  model: string
  prompt_version: string
}
