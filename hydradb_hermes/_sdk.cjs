const { readFileSync } = require("node:fs");
const { HydraDBClient, HydraDBTimeoutError, serialization } = require(process.argv[2]);

async function main() {
  const { operation, token, baseUrl, timeoutInSeconds, headers, request } =
    JSON.parse(readFileSync(0, "utf8"));
  const client = new HydraDBClient({ token, baseUrl, timeoutInSeconds, maxRetries: 0, headers });
  try {
    let response;
    let codec;
    switch (operation) {
      case "query":
        response = await client.query(request);
        codec = serialization.HandlerEnvelopeSearchV2RetrievalResult;
        break;
      case "ingest":
        response = await client.context.ingest(request);
        codec = serialization.HandlerEnvelopeIngestionV2IngestResponse;
        break;
      case "delete":
        response = await client.context.delete(request);
        codec = serialization.HandlerEnvelopeSourcesMemoryDeleteResponse;
        break;
      default:
        throw new Error("Unknown HydraDB SDK operation");
    }
    const envelope = codec.jsonOrThrow(response, {
      unrecognizedObjectKeys: "passthrough",
      allowUnrecognizedUnionMembers: true,
      allowUnrecognizedEnumValues: true,
      skipValidation: true,
    });
    if (envelope.success !== true) {
      return { error: formatError(envelope.error, "HydraDB rejected the request") };
    }
    return { data: envelope.data ?? {} };
  } catch (error) {
    if (error instanceof HydraDBTimeoutError) return { error: "HydraDB SDK request timed out" };
    const status = Number.isInteger(error.statusCode)
      ? `HTTP ${error.statusCode}`
      : "HydraDB SDK request failed";
    return { error: formatError(error.body?.error, status) };
  }
}

function formatError(error, fallback) {
  if (typeof error?.message !== "string") return fallback;
  return typeof error.code === "string" ? `${error.code}: ${error.message}` : error.message;
}

main().then(
  (result) => process.stdout.write(JSON.stringify(result)),
  () => { process.exitCode = 1; },
);
