import { afterEach, describe, expect, it, vi } from "vitest";
import { SoroScanClient, SoroScanValidationError } from "../src/client.js";

const client = () => new SoroScanClient({ baseUrl: "https://api.soroscan.io" });
const params = {
  contractId: "C".repeat(56),
  eventType: "transfer",
  payloadHash: "a".repeat(64),
};

function mockFetch(body: unknown, status: number) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  })));
}

describe("recordEvent()", () => {
  afterEach(() => vi.restoreAllMocks());

  it("posts backend field names and maps a successful response", async () => {
    mockFetch({ status: "submitted", tx_hash: "tx123", transaction_status: "pending" }, 202);
    await expect(client().recordEvent(params)).resolves.toEqual({
      status: "submitted", txHash: "tx123", transactionStatus: "pending", error: undefined,
    });
    const [url, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.soroscan.io/api/ingest/record/");
    expect(JSON.parse(init.body as string)).toEqual({
      contract_id: params.contractId, event_type: params.eventType, payload_hash: params.payloadHash,
    });
  });

  it("returns a failed transaction from the backend's HTTP 400 response", async () => {
    mockFetch({ status: "failed", transaction_status: "FAILED", error: "Simulation failed" }, 400);
    await expect(client().recordEvent(params)).resolves.toEqual({
      status: "failed", txHash: undefined, transactionStatus: "FAILED", error: "Simulation failed",
    });
  });

  it.each([
    [{ ...params, payloadHash: "z".repeat(64) }, "payloadHash"],
    [{ ...params, payloadHash: "a".repeat(63) }, "payloadHash"],
    [{ ...params, eventType: "" }, "eventType"],
    [{ ...params, eventType: "e".repeat(101) }, "eventType"],
    [{ ...params, contractId: "c".repeat(57) }, "contractId"],
  ])("rejects invalid input before sending a request", async (input, field) => {
    vi.stubGlobal("fetch", vi.fn());
    const error = await client().recordEvent(input).catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(SoroScanValidationError);
    expect(error).toMatchObject({ field });
    expect(fetch).not.toHaveBeenCalled();
  });
});
