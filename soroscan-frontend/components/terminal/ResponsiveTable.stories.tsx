import type { Meta, StoryObj } from "@storybook/nextjs-vite"
import { Activity, Hash, User } from "lucide-react"
import { ResponsiveTable, type ColumnDefinition } from "@/components/terminal/ResponsiveTable"

interface ContractRow {
  id: string
  name: string
  status: string
  events: number
}

const SAMPLE_DATA: ContractRow[] = [
  { id: "CABC...1234", name: "Token Contract", status: "healthy", events: 2341 },
  { id: "CDEF...5678", name: "Marketplace", status: "degraded", events: 156 },
  { id: "CGHI...9012", name: "Escrow Vault", status: "paused", events: 0 },
]

const SAMPLE_COLUMNS: ColumnDefinition<ContractRow>[] = [
  { key: "id", label: "ID", icon: Hash, sortable: true, className: "w-32" },
  { key: "name", label: "Name", icon: User, sortable: true },
  { key: "status", label: "Status", sortable: true },
  { key: "events", label: "Events", icon: Activity, sortable: true },
]

const meta: Meta<typeof ResponsiveTable> = {
  title: "Terminal/ResponsiveTable",
  component: ResponsiveTable,
  parameters: {
    layout: "padded",
  },
  tags: ["autodocs"],
}

export default meta
type Story = StoryObj<typeof ResponsiveTable>

export const Default: Story = {
  args: {
    data: SAMPLE_DATA,
    columns: SAMPLE_COLUMNS,
    caption: "Monitored contracts",
  },
}

export const Loading: Story = {
  args: {
    data: SAMPLE_DATA,
    columns: SAMPLE_COLUMNS,
    loading: true,
  },
}

export const Empty: Story = {
  args: {
    data: [],
    columns: SAMPLE_COLUMNS,
    emptyMessage: "No contracts registered",
  },
}

export const AllStates: Story = {
  render: () => (
    <div className="space-y-8">
      <ResponsiveTable data={SAMPLE_DATA} columns={SAMPLE_COLUMNS} caption="Monitored contracts" />
      <ResponsiveTable data={SAMPLE_DATA} columns={SAMPLE_COLUMNS} loading />
      <ResponsiveTable data={[]} columns={SAMPLE_COLUMNS} emptyMessage="No contracts registered" />
    </div>
  ),
}
