import * as React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import OrganizationPageClient from "../OrganizationPageClient";

const mockMembers: Array<{ id: string; email: string; role: string; joinedAt: string; lastActiveAt: string | null }> = [];
const mockOrganization = { id: "org-test", name: "Test Org", billingContact: "billing@test.dev", dataRegion: "us-east", createdAt: "2026-01-01", contractCount: 0, webhookLimit: 10 };
const mockRouter = { replace: jest.fn() };
let mockTab: string | null = null;

jest.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => new URLSearchParams(mockTab ? `tab=${mockTab}` : ""),
}));
jest.mock("@/lib/organization-store", () => ({
  getActiveOrganizationId: jest.fn(() => "org-test"),
  getCurrentUserRole: jest.fn(() => "owner"),
  getOrganization: jest.fn(() => mockOrganization),
  listActivity: jest.fn(() => []),
  listInvitations: jest.fn(() => []),
  listTeamMembers: jest.fn(() => mockMembers),
  removeTeamMember: jest.fn((orgId: string, memberId: string) => {
    const index = mockMembers.findIndex((member) => member.id === memberId);
    if (index < 0) throw new Error("Member not found");
    mockMembers.splice(index, 1);
    return true;
  }),
  inviteTeamMember: jest.fn((orgId: string, email: string, role: string) => {
    mockMembers.push({ id: `member-${mockMembers.length}`, email, role, joinedAt: "2026-01-01", lastActiveAt: null });
    return { success: true, invitationId: "invite-1", message: `Invitation sent to ${email}` };
  }),
}));

jest.mock("@/components/layout/AppShell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
jest.mock("@/components/organization/OrganizationSwitcher", () => ({ OrganizationSwitcher: () => <div /> }));
jest.mock("@/components/organization/OrganizationSettingsPage", () => ({ OrganizationSettingsPage: () => <div /> }));
jest.mock("@/components/organization/TeamMembersTable", () => ({
  TeamMembersTable: ({ members, onRequestRemove }: { members: typeof mockMembers; onRequestRemove: (member: typeof mockMembers[number]) => void }) => (
    <div>
      {members.length ? members.map((member) => <p key={member.id}>{member.email}</p>) : <p>No members</p>}
      {members.filter((member) => member.role !== "owner").map((member) => (
        <button key={member.id} onClick={() => onRequestRemove(member)}>Remove {member.email}</button>
      ))}
    </div>
  ),
}));
jest.mock("@/components/organization/InvitationStatus", () => ({ InvitationStatus: () => <div /> }));
jest.mock("@/components/organization/RolePermissionMatrix", () => ({ RolePermissionMatrix: () => <div>Roles panel</div> }));
jest.mock("@/components/organization/OrganizationActivityLog", () => ({ OrganizationActivityLog: () => <div /> }));
jest.mock("@/components/organization/OrganizationCreateWizard", () => ({ OrganizationCreateWizard: () => <div /> }));

const store = jest.requireMock("@/lib/organization-store") as {
  getActiveOrganizationId: jest.Mock;
  listTeamMembers: jest.Mock;
  removeTeamMember: jest.Mock;
  inviteTeamMember: jest.Mock;
};

describe("OrganizationPageClient", () => {
  beforeEach(() => {
    mockTab = null;
    mockMembers.splice(0, mockMembers.length,
      { id: "owner", email: "owner@test.dev", role: "owner", joinedAt: "2026-01-01", lastActiveAt: null },
      { id: "member-1", email: "alice@test.dev", role: "admin", joinedAt: "2026-01-02", lastActiveAt: null },
    );
    jest.clearAllMocks();
    store.getActiveOrganizationId.mockReturnValue("org-test");
    store.listTeamMembers.mockImplementation(() => mockMembers);
    store.removeTeamMember.mockImplementation((_orgId: string, memberId: string) => {
      const index = mockMembers.findIndex((member) => member.id === memberId);
      if (index < 0) throw new Error("Member not found");
      mockMembers.splice(index, 1);
      return true;
    });
  });

  it("renders the organization and populated member list", () => {
    render(<OrganizationPageClient />);
    expect(screen.getByText("Test Org")).toBeInTheDocument();
    expect(screen.getByText("alice@test.dev")).toBeInTheDocument();
    expect(screen.getByText("owner@test.dev")).toBeInTheDocument();
  });

  it("renders the initial unloaded organization fallback", () => {
    const effect = jest.spyOn(React, "useEffect").mockImplementationOnce(() => {});
    render(<OrganizationPageClient />);
    effect.mockRestore();
    expect(screen.getByText("your workspace")).toBeInTheDocument();
    expect(screen.queryByText("alice@test.dev")).not.toBeInTheDocument();
  });

  it("shows the empty member state and invite action", () => {
    mockMembers.splice(0);
    render(<OrganizationPageClient />);
    expect(screen.getByText("No members")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Invite member" })).toBeInTheDocument();
  });

  it("opens invite, records a successful invite, and refreshes the member list", () => {
    render(<OrganizationPageClient />);
    fireEvent.click(screen.getByRole("button", { name: "Invite member" }));
    fireEvent.change(screen.getByLabelText("Email address(es)"), { target: { value: "new@test.dev" } });
    fireEvent.click(screen.getByRole("button", { name: "Send invite" }));
    expect(store.inviteTeamMember).toHaveBeenCalledWith("org-test", "new@test.dev", "viewer");
    expect(screen.getByText("new@test.dev")).toBeInTheDocument();
    expect(store.listTeamMembers.mock.calls.length).toBeGreaterThan(1);
  });

  it("leaves the member list unchanged when removal is cancelled", () => {
    render(<OrganizationPageClient />);
    fireEvent.click(screen.getByRole("button", { name: "Remove alice@test.dev" }));
    expect(screen.getByText(/revoke alice@test.dev/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByText("alice@test.dev")).toBeInTheDocument();
    expect(store.removeTeamMember).not.toHaveBeenCalled();
  });

  it("confirms removal and refreshes the member list", () => {
    render(<OrganizationPageClient />);
    fireEvent.click(screen.getByRole("button", { name: "Remove alice@test.dev" }));
    fireEvent.change(screen.getByLabelText("Confirmation"), { target: { value: "alice@test.dev" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove member" }));
    expect(store.removeTeamMember).toHaveBeenCalledWith("org-test", "member-1");
    expect(screen.queryByText("alice@test.dev")).not.toBeInTheDocument();
  });

  it("shows a removal API error without crashing or discarding the member", () => {
    store.removeTeamMember.mockImplementation(() => { throw new Error("Removal failed"); });
    render(<OrganizationPageClient />);
    fireEvent.click(screen.getByRole("button", { name: "Remove alice@test.dev" }));
    fireEvent.change(screen.getByLabelText("Confirmation"), { target: { value: "alice@test.dev" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove member" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Removal failed");
    expect(screen.getByText("alice@test.dev")).toBeInTheDocument();
  });

  it("follows the selected tab in the URL", () => {
    mockTab = "activity";
    render(<OrganizationPageClient />);
    expect(screen.getByRole("button", { name: "Activity" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(mockRouter.replace).toHaveBeenCalledWith("/organization?tab=settings");
  });

  it("renders the tab selected in the URL", () => {
    mockTab = "roles";
    render(<OrganizationPageClient />);
    expect(screen.getByText("Roles panel")).toBeInTheDocument();
  });
});
