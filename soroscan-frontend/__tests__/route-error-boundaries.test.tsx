import { fireEvent, render, screen } from "@testing-library/react"
import AdminError from "@/app/admin/error"
import ContractsError from "@/app/contracts/error"
import DashboardError from "@/app/dashboard/error"
import EventsError from "@/app/events/error"
import LiveError from "@/app/live/error"
import OrganizationError from "@/app/organization/error"
import SettingsError from "@/app/settings/error"
import WebhooksError from "@/app/webhooks/error"

const makeError = (message = "internal failure") =>
  Object.assign(new Error(message), { digest: "digest-123" })

describe.each([
  ["dashboard", DashboardError],
  ["contracts", ContractsError],
  ["events", EventsError],
  ["live", LiveError],
  ["webhooks", WebhooksError],
  ["settings", SettingsError],
  ["organization", OrganizationError],
] as const)("%s error boundary", (_route, ErrorBoundary) => {
  it("shows a retry and error digest", () => {
    const reset = jest.fn()
    const consoleError = jest.spyOn(console, "error").mockImplementation(() => {})

    render(<ErrorBoundary error={makeError()} reset={reset} />)

    expect(screen.getByRole("heading", { name: /something went wrong/i })).toBeInTheDocument()
    expect(screen.getByText(/this section couldn't be loaded/i)).toBeInTheDocument()
    expect(screen.getByText(/digest: digest-123/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(reset).toHaveBeenCalledTimes(1)

    consoleError.mockRestore()
  })
})

describe("admin error boundary", () => {
  it("hides error details and retries without logging the error", () => {
    const reset = jest.fn()
    const consoleError = jest.spyOn(console, "error").mockImplementation(() => {})

    render(<AdminError error={makeError()} reset={reset} />)

    expect(screen.getByText(/this section couldn't be loaded/i)).toBeInTheDocument()
    expect(screen.queryByText(/internal failure|digest-123/i)).not.toBeInTheDocument()
    expect(consoleError).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(reset).toHaveBeenCalledTimes(1)

    consoleError.mockRestore()
  })
})
