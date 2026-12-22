import * as React from "react"
import { fireEvent, render, screen } from "@testing-library/react"
import DeveloperPortalPage from "../page"

jest.mock("next/dynamic", () => ({
  __esModule: true,
  default: () => () => <div data-testid="api-explorer">API Explorer</div>,
}))

jest.mock("@/components/terminal/landing/Navbar", () => ({
  Navbar: () => <nav data-testid="navbar" />,
}))

jest.mock("@/components/terminal/landing/Footer", () => ({
  Footer: () => <footer data-testid="footer" />,
}))

jest.mock("@/components/developer/SchemaBrowser", () => ({
  SchemaBrowser: ({ className }: { className?: string }) => (
    <div data-testid="schema-browser" data-class-name={className}>
      Schema Browser Panel
    </div>
  ),
}))

jest.mock("@/components/developer/CodeSampleGenerator", () => ({
  CodeSampleGenerator: () => <div data-testid="code-samples">Code Samples Panel</div>,
}))

jest.mock("@/components/developer/WebhookSchemaViewer", () => ({
  WebhookSchemaViewer: () => <div data-testid="webhooks">Webhooks Panel</div>,
}))

jest.mock("@/components/developer/QuickstartGuide", () => ({
  QuickstartGuide: () => <div data-testid="quickstart">Quickstart Panel</div>,
}))

jest.mock("@/components/developer/RateLimitStatus", () => ({
  RateLimitStatus: ({ pollIntervalMs }: { pollIntervalMs?: number }) => (
    <div data-testid="rate-limit-status" data-poll-interval={pollIntervalMs}>
      Rate Limits Panel
    </div>
  ),
}))

const SECTIONS = [
  { id: "playground", label: "API Playground", panel: "api-explorer" },
  { id: "schema", label: "Schema Browser", panel: "schema-browser" },
  { id: "code-samples", label: "Code Samples", panel: "code-samples" },
  { id: "webhooks", label: "Webhooks", panel: "webhooks" },
  { id: "quickstart", label: "Quickstart", panel: "quickstart" },
  { id: "rate-limits", label: "Rate Limits", panel: "rate-limit-status" },
]

const HERO_LINKS = [
  { name: /Swagger UI/i, href: "/api/docs/" },
  { name: /ReDoc/i, href: "/api/redoc/" },
  { name: /GitHub/i, href: "https://github.com/SoroScan/soroscan" },
]

describe("DeveloperPortalPage", () => {
  const fetchMock = jest.fn()

  beforeEach(() => {
    fetchMock.mockReset()
    fetchMock.mockImplementation(() => {
      throw new Error("Network unavailable")
    })
    global.fetch = fetchMock as unknown as typeof fetch
  })

  it("renders all section tabs and documentation links without network access", () => {
    render(<DeveloperPortalPage />)

    const tablist = screen.getByRole("tablist", { name: "Developer portal sections" })
    expect(tablist).toBeInTheDocument()

    for (const { label } of SECTIONS) {
      expect(screen.getByRole("tab", { name: new RegExp(label, "i") })).toBeInTheDocument()
    }

    expect(screen.getByRole("link", { name: /Quickstart Guide/i })).toHaveAttribute(
      "href",
      "/developer-portal/docs/quickstart"
    )
    expect(screen.getByRole("link", { name: /Contracts API/i })).toHaveAttribute(
      "href",
      "/developer-portal/docs/api-reference/contracts"
    )
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it("defaults to the quickstart panel", () => {
    render(<DeveloperPortalPage />)

    expect(screen.getByRole("tab", { name: /Quickstart/i })).toHaveAttribute(
      "aria-selected",
      "true"
    )
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", "tabpanel-quickstart")
    expect(screen.getByTestId("quickstart")).toBeInTheDocument()
  })

  it.each(SECTIONS)("shows the $label panel when its tab is activated", ({ id, label, panel }) => {
    render(<DeveloperPortalPage />)

    const tab = screen.getByRole("tab", { name: new RegExp(label, "i") })
    fireEvent.click(tab)

    expect(tab).toHaveAttribute("aria-selected", "true")
    const tabpanel = screen.getByRole("tabpanel")
    expect(tabpanel).toHaveAttribute("id", `tabpanel-${id}`)
    expect(tabpanel).toHaveAttribute("aria-labelledby", `tab-${id}`)
    expect(screen.getAllByTestId(panel).length).toBeGreaterThan(0)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it("renders hero links pointing at the API documentation routes", () => {
    render(<DeveloperPortalPage />)

    for (const { name, href } of HERO_LINKS) {
      expect(screen.getByRole("link", { name })).toHaveAttribute("href", href)
    }
  })
})
