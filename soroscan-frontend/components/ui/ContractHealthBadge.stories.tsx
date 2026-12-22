import type { Meta, StoryObj } from "@storybook/nextjs-vite"
import { ContractHealthBadge, HEALTH_STATUS_CONFIG, type ContractHealthStatus } from "@/components/ui/ContractHealthBadge"

const STATUSES = Object.keys(HEALTH_STATUS_CONFIG) as ContractHealthStatus[]

const meta: Meta<typeof ContractHealthBadge> = {
  title: "Domain/ContractHealthBadge",
  component: ContractHealthBadge,
  parameters: {
    layout: "centered",
  },
  tags: ["autodocs"],
  argTypes: {
    status: {
      control: "select",
      options: STATUSES,
    },
    size: {
      control: "select",
      options: ["sm", "md", "lg"],
    },
    variant: {
      control: "select",
      options: ["default", "compact", "pill", "square"],
    },
    glow: {
      control: "select",
      options: ["none", "subtle", "moderate", "intense"],
    },
  },
}

export default meta
type Story = StoryObj<typeof ContractHealthBadge>

export const Healthy: Story = {
  args: { status: "healthy" },
}

export const Degraded: Story = {
  args: { status: "degraded" },
}

export const Paused: Story = {
  args: { status: "paused" },
}

export const Error: Story = {
  args: { status: "error" },
}

export const DotOnly: Story = {
  args: { status: "healthy", dotOnly: true },
}

export const WithMetrics: Story = {
  args: {
    status: "healthy",
    variant: "pill",
    size: "lg",
    metrics: { eventCount: 1234, uptime: "99.9%" },
  },
}

export const AllVariants: Story = {
  render: () => (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        {STATUSES.map((status) => (
          <ContractHealthBadge key={status} status={status} />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        {(["sm", "md", "lg"] as const).map((size) => (
          <ContractHealthBadge key={size} status="healthy" size={size} />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        {(["default", "compact", "pill", "square"] as const).map((variant) => (
          <ContractHealthBadge key={variant} status="degraded" variant={variant} />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        {(["none", "subtle", "moderate", "intense"] as const).map((glow) => (
          <ContractHealthBadge key={glow} status="paused" glow={glow} />
        ))}
      </div>
    </div>
  ),
}
