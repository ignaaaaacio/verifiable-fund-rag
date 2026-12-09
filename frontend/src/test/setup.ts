import { cleanup } from "@testing-library/react"
import { afterEach, expect } from "vitest"
import "@testing-library/jest-dom/vitest"
import * as axeMatchers from "vitest-axe/matchers"

expect.extend(axeMatchers)

declare module "vitest" {
  interface Assertion<T> {
    toHaveNoViolations(): T
  }
}

afterEach(() => {
  cleanup()
})
