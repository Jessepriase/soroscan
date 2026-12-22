import { fireEvent, render, screen } from "@testing-library/react";
import SettingsShell from "../SettingsShell";

let mockQuery = "";
const mockRouter = { replace: jest.fn((url: string) => { mockQuery = url.split("?")[1] ?? ""; }) };
jest.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  usePathname: () => "/settings",
  useSearchParams: () => new URLSearchParams(mockQuery),
}));

jest.mock("../components/AccountSettings", () => () => <div>Account panel</div>);
jest.mock("../components/ThemeSelector", () => () => <div>Theme panel</div>);
jest.mock("../components/NotificationPrefs", () => () => <div>Notifications panel</div>);
jest.mock("../components/APIKeyManager", () => () => <div>API Keys panel</div>);
jest.mock("../components/WebhookManager", () => () => <div>Webhooks panel</div>);
jest.mock("../components/BillingOverview", () => () => <div>Billing panel</div>);
jest.mock("../components/ComplianceSettings", () => () => <div>Compliance panel</div>);

const tabs = [
  ["Account", "account", "Account panel"],
  ["Theme", "theme", "Theme panel"],
  ["Notifications", "notifications", "Notifications panel"],
  ["API Keys", "apiKeys", "API Keys panel"],
  ["Webhooks", "webhooks", "Webhooks panel"],
  ["Billing", "billing", "Billing panel"],
  ["Compliance", "compliance", "Compliance panel"],
] as const;

describe("SettingsShell", () => {
  beforeEach(() => { mockQuery = ""; mockRouter.replace.mockClear(); });

  it("shows the account tab by default", () => {
    render(<SettingsShell />);
    expect(screen.getByText("Account panel")).toBeInTheDocument();
    expect(screen.queryByText("Theme panel")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Account" }).className).toContain("bg-green-400/15");
  });

  it.each(tabs)("switches to %s and marks it active", (label, id, panel) => {
    const { rerender } = render(<SettingsShell />);
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(mockRouter.replace).toHaveBeenCalledWith(`/settings?tab=${id}`);
    rerender(<SettingsShell />);
    expect(screen.getByText(panel)).toBeInTheDocument();
    expect(screen.getAllByText(/panel$/)).toHaveLength(1);
    expect(screen.getByRole("button", { name: label }).className).toContain("bg-green-400/15");
  });
});
