import type { Meta, StoryObj } from "@storybook/nextjs-vite"
import { Button } from "@/components/terminal/Button"
import { Card } from "@/components/terminal/Card"
import { Input } from "@/components/terminal/Input"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/terminal/Table"

const meta: Meta<typeof Button> = {
  title: "Terminal/Components",
  component: Button,
  parameters: {
    layout: "padded",
  },
  tags: ["autodocs"],
}

export default meta
type Story = StoryObj<typeof Button>

export const ButtonVariants: Story = {
  render: () => (
    <div className="flex flex-wrap gap-4">
      <Button variant="primary">ACCESS_DATABASE</Button>
      <Button variant="secondary">SCAN_MODULES</Button>
      <Button variant="danger">WIPE_CACHE</Button>
    </div>
  ),
}

export const DataContainer: Story = {
  render: () => (
    <Card title="NETWORK_TRAFFIC">
      <div className="space-y-2 text-sm">
        <div className="flex justify-between">
          <span>INBOUND:</span>
          <span className="text-terminal-cyan">1.2 GB/S</span>
        </div>
        <div className="flex justify-between">
          <span>OUTBOUND:</span>
          <span className="text-terminal-cyan">0.8 GB/S</span>
        </div>
      </div>
    </Card>
  ),
}

export const RegistryTable: Story = {
  render: () => (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>PID</TableHead>
          <TableHead>USER</TableHead>
          <TableHead>CPU</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        <TableRow>
          <TableCell>1024</TableCell>
          <TableCell>ROOT</TableCell>
          <TableCell>0.5%</TableCell>
        </TableRow>
        <TableRow>
          <TableCell>2048</TableCell>
          <TableCell>USR_01</TableCell>
          <TableCell>15.2%</TableCell>
        </TableRow>
      </TableBody>
    </Table>
  ),
}

export const CommandInput: Story = {
  render: () => (
    <div className="max-w-md">
      <Input label="COMMAND_PROMPT" placeholder="Enter instruction..." />
    </div>
  ),
}
