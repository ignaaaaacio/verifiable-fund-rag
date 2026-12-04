import type { AskResponse } from "./types"

export const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "")

export class AskError extends Error {
  status: number | null

  constructor(status: number | null) {
    super(status == null ? "network" : `HTTP ${status}`)
    this.name = "AskError"
    this.status = status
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
  if (!response.ok) throw new AskError(response.status)
  return response.json() as Promise<AskResponse>
}
