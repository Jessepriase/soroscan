"use client"

import { useEffect } from "react"
import { Button } from "@/components/terminal/Button"

interface RouteErrorProps {
  error: Error & { digest?: string }
  reset: () => void
  showDetails?: boolean
}

export function RouteError({
  error,
  reset,
  showDetails = true,
}: RouteErrorProps) {
  useEffect(() => {
    if (showDetails) {
      console.error("Route error boundary caught:", error)
    }
  }, [error, showDetails])

  const developmentMessage =
    process.env.NODE_ENV !== "production" ? error.message : null
  const details = showDetails && (developmentMessage || error.digest)

  return (
    <div className="min-h-[60vh] flex items-center justify-center px-4 py-16">
      <div className="w-full max-w-2xl border-terminal border-terminal-danger/40 bg-terminal-black p-8 sm:p-12">
        <p className="font-terminal-mono text-terminal-danger/70 text-sm tracking-widest mb-4">
          RUNTIME ERROR
        </p>

        <h1 className="font-terminal-mono text-terminal-danger text-2xl sm:text-4xl font-bold mb-6">
          Something went wrong
        </h1>

        <p className="font-terminal-mono text-terminal-green/60 text-xs sm:text-sm mb-8">
          This section couldn&apos;t be loaded. You can retry without losing the
          rest of the app.
        </p>

        {details && (
          <pre className="font-terminal-mono text-xs text-terminal-danger/70 bg-terminal-black border border-terminal-danger/20 p-4 mb-6 overflow-x-auto whitespace-pre-wrap">
            {developmentMessage}
            {developmentMessage && error.digest ? "\n\n" : ""}
            {error.digest ? `digest: ${error.digest}` : ""}
          </pre>
        )}

        <Button variant="primary" size="default" onClick={reset}>
          Try again
        </Button>
      </div>
    </div>
  )
}
