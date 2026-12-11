import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { axe } from "vitest-axe"

import App, { EXAMPLES } from "./App"
import type { AskResponse } from "./types"

function response(status: AskResponse["status"], claims: AskResponse["claims"]): AskResponse {
  return {
    status,
    route: status === "declined" ? "number" : "mixed",
    answer: status === "insufficient_evidence" ? "insufficient evidence" : "answer",
    claims,
    gates: {
      g1: { kept: 2, dropped: 0 },
      g2: { kept: 2, dropped: 0 },
      g4: { pass: status !== "insufficient_evidence", reason: status === "insufficient_evidence" ? "no evidence" : "facts found" },
    },
    timings_ms: { total: 1500 },
    model: "gpt-6-luna",
    prompt_version: "v1",
  }
}

const answered = response("answered", [
  {
    text: "The expense ratio is 0.58%.",
    kind: "fact",
    citations: [
      {
        type: "fact",
        fund: "The Growth Fund of America",
        class_name: "Class A",
        ticker: "AGTHX",
        value: "0.58%",
        accession: "0000051931-26-000001",
        filed: "2026-01-15",
        cik: "0000051931",
      },
      {
        type: "fact",
        fund: "The Growth Fund of America",
        class_name: "Class C",
        ticker: "GFACX",
        value: "1.38%",
        accession: "0000051931-26-000001",
        filed: "2026-01-15",
        cik: "51931",
      },
    ],
  },
  {
    text: "It invests in growth stocks.",
    kind: "fact",
    citations: [
      {
        type: "passage",
        fund: "The Growth Fund of America",
        section: "Strategy",
        text: "A".repeat(300),
        accession: "0000051931-26-000001",
        filed: "2026-01-15",
        cik: "51931",
      },
    ],
  },
])

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn())
})

describe("ask screen", () => {
  it("renders the example chips", () => {
    render(<App />)
    for (const example of EXAMPLES) {
      expect(screen.getByRole("button", { name: example })).toBeInTheDocument()
    }
  })

  it("links to the project page", () => {
    render(<App />)
    expect(screen.getByRole("link", { name: "About this project" })).toHaveAttribute("href", "/project/")
  })

  it("submits the question to the API", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => answered,
    } as Response)
    render(<App />)
    await user.click(screen.getByRole("button", { name: EXAMPLES[0] }))
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/v1/ask",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ question: EXAMPLES[0] }),
      }),
    )
    expect(screen.getByLabelText("Question")).toHaveValue(EXAMPLES[0])
  })

  it("numbers two claims and three citations", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => answered,
    } as Response)
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "fees")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByText("Answered")).toBeInTheDocument()
    expect(screen.getByText(/The expense ratio is 0\.58%/)).toBeInTheDocument()
    expect(screen.getByText(/It invests in growth stocks/)).toBeInTheDocument()
    expect(document.querySelectorAll("sup")).toHaveLength(3)
    expect([...document.querySelectorAll("sup")].map((node) => node.textContent)).toEqual(["[1]", "[2]", "[3]"])
    const items = screen.getAllByRole("listitem")
    const sources = items.filter((item) => item.closest("ol"))
    expect(sources).toHaveLength(3)
    expect(sources[0]).toHaveTextContent("AGTHX")
    expect(sources[0]).toHaveTextContent("0.58%")
    expect(sources[0]).toHaveTextContent("Filed 2026-01-15")
    expect(sources[2]).toHaveTextContent("Strategy")
    expect(sources[0].querySelector("a")).toHaveAttribute(
      "href",
      "https://www.sec.gov/Archives/edgar/data/51931/000005193126000001/",
    )
  })

  it("renders the declined and insufficient evidence badges", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () =>
        response("declined", [
          {
            text: "VFIAX expenses are 0.04%.",
            kind: "fact",
            citations: [{ type: "fact", ticker: "VFIAX", value: "0.04%" }],
          },
        ]),
    } as Response)
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "Which is better?")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByText("Recommendation declined; facts shown")).toBeInTheDocument()

    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => response("insufficient_evidence", []),
    } as Response)
    await user.clear(screen.getByLabelText("Question"))
    await user.type(screen.getByLabelText("Question"), "Something else")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByText("Insufficient evidence")).toBeInTheDocument()
  })

  it("lists a claim G3 dropped", async () => {
    const user = userEvent.setup()
    const body = response("answered", answered.claims)
    body.gates.g3 = {
      kept: 1,
      dropped: 1,
      drops: [{ reason: "the passage does not say this" }],
    }
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => body,
    } as Response)
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "fees")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    await user.click(screen.getByText("Details"))
    expect(screen.getByText("kept 1, dropped 1")).toBeInTheDocument()
    expect(screen.getByText("the passage does not say this")).toBeInTheDocument()
    const labels = screen.getAllByRole("term").map((node) => node.textContent)
    expect(labels.indexOf("G3")).toBe(labels.indexOf("G2") + 1)
    expect(labels.indexOf("G4")).toBe(labels.indexOf("G3") + 1)
  })

  it("shows the HTTP status when the API returns 500", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({}),
    } as Response)
    render(<App />)
    const box = screen.getByLabelText("Question")
    await user.type(box, "What is the expense ratio of AGTHX?")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByRole("alert")).toHaveTextContent("HTTP 500")
    expect(box).toHaveValue("What is the expense ratio of AGTHX?")
  })

  it("shows the database message on 503 and keeps the question", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({
        error: "database_unavailable",
        message: "The fund database is temporarily unavailable. Please try again.",
      }),
    } as Response)
    render(<App />)
    const box = screen.getByLabelText("Question")
    await user.type(box, "What is the expense ratio of AGTHX?")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The fund database is temporarily unavailable. Please try again.",
    )
    expect(box).toHaveValue("What is the expense ratio of AGTHX?")
  })
})

async function noViolations() {
  document.documentElement.lang = "en"
  document.title = "FundRAG"
  // jsdom cannot measure color, and axe's contrast check needs a canvas.
  const results = await axe(document.body, { rules: { "color-contrast": { enabled: false } } })
  expect(results).toHaveNoViolations()
}

function ok(body: AskResponse): Response {
  return { ok: true, status: 200, json: async () => body } as Response
}

describe("accessibility", () => {
  it("has no axe violations when the page is empty", async () => {
    render(<App />)
    await noViolations()
  })

  it("has no axe violations on an answer with the details open", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue(ok(answered))
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "fees")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    await user.click(screen.getByRole("button", { name: "Details" }))
    expect(screen.getByRole("button", { name: "Details" })).toHaveAttribute("aria-expanded", "true")
    await noViolations()
  })

  it("has no axe violations for insufficient evidence", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue(ok(response("insufficient_evidence", [])))
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "fees")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByText("Insufficient evidence")).toBeInTheDocument()
    await noViolations()
  })

  it("has no axe violations on a 503 error", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({
        message: "The fund database is temporarily unavailable. Please try again.",
      }),
    } as Response)
    render(<App />)
    await user.type(screen.getByLabelText("Question"), "fees")
    await user.click(screen.getByRole("button", { name: "Ask" }))
    expect(screen.getByRole("alert")).toBeInTheDocument()
    await noViolations()
  })

  it("submits from the keyboard and moves focus to the answer heading", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue(ok(answered))
    render(<App />)
    await user.tab()
    expect(screen.getByRole("link", { name: "About this project" })).toHaveFocus()
    await user.tab()
    const box = screen.getByLabelText("Question")
    expect(box).toHaveFocus()
    await user.keyboard("What is the expense ratio of AGTHX?")
    await user.keyboard("{Enter}")
    expect(await screen.findByRole("heading", { name: "Answer" })).toHaveFocus()
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/v1/ask",
      expect.objectContaining({ body: JSON.stringify({ question: "What is the expense ratio of AGTHX?" }) }),
    )
  })

  it("reaches an example question with the keyboard and submits it", async () => {
    const user = userEvent.setup()
    vi.mocked(fetch).mockResolvedValue(ok(answered))
    render(<App />)
    await user.tab()
    await user.tab()
    await user.tab()
    expect(screen.getByRole("button", { name: EXAMPLES[0] })).toHaveFocus()
    await user.keyboard("{Enter}")
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/v1/ask",
      expect.objectContaining({ body: JSON.stringify({ question: EXAMPLES[0] }) }),
    )
    expect(await screen.findByRole("heading", { name: "Answer" })).toHaveFocus()
  })
})
