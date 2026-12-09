import type { AskResponse } from "./types"

export const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "")

export class AskError extends Error {
  status: number | null
  detail: string | null

  constructor(status: number | null, detail: string | null = null) {
    super(detail ?? (status == null ? "network" : `HTTP ${status}`))
    this.name = "AskError"
    this.status = status
    this.detail = detail
  }
}

export async function askQuestion(question: string): Promise<AskResponse> {
  let response: Response
  try {
    response = await fetch(`${API_URL}/v1/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    })
  } catch {
    throw new AskError(null)
  }
  if (!response.ok) {
    let detail: string | null = null
    if (response.status === 503) {
      try {
        const body = (await response.json()) as { message?: unknown }
        detail = typeof body.message === "string" ? body.message : null
      } catch {
        detail = null
      }
    }
    throw new AskError(response.status, detail)
  }
  return response.json() as Promise<AskResponse>
}
