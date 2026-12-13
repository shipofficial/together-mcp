# Quality Scorecard: Together AI MCP Server

Generated 2026-12-13 21:45 IST by mcp-harness against a local mock API built from the vendor's OpenAPI spec (no vendor keys used).

**Readiness: 100.0/100**  |  Tests: **101/101 passed**  |  Tools: **22** ({'read': 15, 'write': 5, 'destructive': 2})  |  Annotation coverage: **100.0%**

| Metric | Value |
|---|---|
| Spec | Together APIs 2.0.0 (openapi-3.1.0, 197 operations, sha256 `f5e831757946…`) |
| Avg tool definition size (est. tokens) | 177.8 |
| Largest tool definition (est. tokens) | 595 |
| All tool definitions (bytes) | 17120 |

## Score components
| Component | Points |
|---|---|
| tests_pass_rate (40) | 40.0 |
| annotation_coverage (15) | 15.0 |
| schema_compactness (15) | 15.0 |
| description_quality (10) | 10.0 |
| tool_count_in_10_25 (5) | 5 |
| packaging (15) | 15.0 |

## Tests by category
| Category | Passed | Failed |
|---|---|---|
| packaging | 14 | 0 |
| safety | 4 | 0 |
| schema | 24 | 0 |
| invoke | 44 | 0 |
| reliability | 8 | 0 |
| validation | 2 | 0 |
| auth | 2 | 0 |
| transport | 3 | 0 |

## All tests
| Result | Category | Test |
|---|---|---|
| PASS | packaging | pyproject.toml present |
| PASS | packaging | Dockerfile present |
| PASS | packaging | server.json present |
| PASS | packaging | .env.example present |
| PASS | packaging | README.md present |
| PASS | packaging | LICENSE present |
| PASS | packaging | mcpgen.lock.json present |
| PASS | packaging | server.json registry metadata valid |
| PASS | packaging | README has Claude Desktop snippet |
| PASS | packaging | README has Cursor snippet |
| PASS | packaging | README has Windsurf snippet |
| PASS | packaging | README has Docker snippet |
| PASS | packaging | Dockerfile runs non-root HTTP transport w/ healthcheck |
| PASS | packaging | .env.example lists all credential vars |
| PASS | safety | default mode exposes only read-only tools |
| PASS | safety | every default-mode tool has readOnlyHint=true |
| PASS | safety | ENABLE_WRITES exposes writes but not destructive |
| PASS | schema | all manifest tools listed in full mode |
| PASS | schema | tool names unique |
| PASS | schema | together_get_whoami: name/schema/annotations/description |
| PASS | schema | together_get_billing_usage: name/schema/annotations/description |
| PASS | schema | together_list_fine_tunes: name/schema/annotations/description |
| PASS | schema | together_get_fine_tune: name/schema/annotations/description |
| PASS | schema | together_list_fine_tune_events: name/schema/annotations/description |
| PASS | schema | together_list_fine_tune_checkpoints: name/schema/annotations/description |
| PASS | schema | together_list_files: name/schema/annotations/description |
| PASS | schema | together_get_file: name/schema/annotations/description |
| PASS | schema | together_list_batches: name/schema/annotations/description |
| PASS | schema | together_get_batch: name/schema/annotations/description |
| PASS | schema | together_list_evaluations: name/schema/annotations/description |
| PASS | schema | together_get_evaluation_status: name/schema/annotations/description |
| PASS | schema | together_list_deployments: name/schema/annotations/description |
| PASS | schema | together_get_deployment: name/schema/annotations/description |
| PASS | schema | together_get_deployment_logs: name/schema/annotations/description |
| PASS | schema | together_create_chat_completion: name/schema/annotations/description |
| PASS | schema | together_create_embeddings: name/schema/annotations/description |
| PASS | schema | together_rerank_documents: name/schema/annotations/description |
| PASS | schema | together_create_batch: name/schema/annotations/description |
| PASS | schema | together_create_fine_tune: name/schema/annotations/description |
| PASS | schema | together_cancel_fine_tune: name/schema/annotations/description |
| PASS | schema | together_delete_file: name/schema/annotations/description |
| PASS | invoke | together_get_whoami (required args) -> GET /v3/whoami |
| PASS | invoke | together_get_whoami (full args) -> GET /v3/whoami |
| PASS | invoke | together_get_billing_usage (required args) -> GET /v1/billing/usage |
| PASS | invoke | together_get_billing_usage (full args) -> GET /v1/billing/usage |
| PASS | invoke | together_list_fine_tunes (required args) -> GET /v1/fine-tunes |
| PASS | invoke | together_list_fine_tunes (full args) -> GET /v1/fine-tunes |
| PASS | invoke | together_get_fine_tune (required args) -> GET /v1/fine-tunes/{id} |
| PASS | invoke | together_get_fine_tune (full args) -> GET /v1/fine-tunes/{id} |
| PASS | invoke | together_list_fine_tune_events (required args) -> GET /v1/fine-tunes/{id}/events |
| PASS | invoke | together_list_fine_tune_events (full args) -> GET /v1/fine-tunes/{id}/events |
| PASS | invoke | together_list_fine_tune_checkpoints (required args) -> GET /v1/fine-tunes/{id}/checkpoints |
| PASS | invoke | together_list_fine_tune_checkpoints (full args) -> GET /v1/fine-tunes/{id}/checkpoints |
| PASS | invoke | together_list_files (required args) -> GET /v1/files |
| PASS | invoke | together_list_files (full args) -> GET /v1/files |
| PASS | invoke | together_get_file (required args) -> GET /v1/files/{id} |
| PASS | invoke | together_get_file (full args) -> GET /v1/files/{id} |
| PASS | invoke | together_list_batches (required args) -> GET /v1/batches |
| PASS | invoke | together_list_batches (full args) -> GET /v1/batches |
| PASS | invoke | together_get_batch (required args) -> GET /v1/batches/{id} |
| PASS | invoke | together_get_batch (full args) -> GET /v1/batches/{id} |
| PASS | invoke | together_list_evaluations (required args) -> GET /v1/evaluation |
| PASS | invoke | together_list_evaluations (full args) -> GET /v1/evaluation |
| PASS | invoke | together_get_evaluation_status (required args) -> GET /v1/evaluation/{id}/status |
| PASS | invoke | together_get_evaluation_status (full args) -> GET /v1/evaluation/{id}/status |
| PASS | invoke | together_list_deployments (required args) -> GET /v1/deployments |
| PASS | invoke | together_list_deployments (full args) -> GET /v1/deployments |
| PASS | invoke | together_get_deployment (required args) -> GET /v1/deployments/{id} |
| PASS | invoke | together_get_deployment (full args) -> GET /v1/deployments/{id} |
| PASS | invoke | together_get_deployment_logs (required args) -> GET /v1/deployments/{id}/logs |
| PASS | invoke | together_get_deployment_logs (full args) -> GET /v1/deployments/{id}/logs |
| PASS | invoke | together_create_chat_completion (required args) -> POST /v1/chat/completions |
| PASS | invoke | together_create_chat_completion (full args) -> POST /v1/chat/completions |
| PASS | invoke | together_create_embeddings (required args) -> POST /v1/embeddings |
| PASS | invoke | together_create_embeddings (full args) -> POST /v1/embeddings |
| PASS | invoke | together_rerank_documents (required args) -> POST /v1/rerank |
| PASS | invoke | together_rerank_documents (full args) -> POST /v1/rerank |
| PASS | invoke | together_create_batch (required args) -> POST /v1/batches |
| PASS | invoke | together_create_batch (full args) -> POST /v1/batches |
| PASS | invoke | together_create_fine_tune (required args) -> POST /v1/fine-tunes |
| PASS | invoke | together_create_fine_tune (full args) -> POST /v1/fine-tunes |
| PASS | invoke | together_cancel_fine_tune (required args) -> POST /v1/fine-tunes/{id}/cancel |
| PASS | invoke | together_cancel_fine_tune (full args) -> POST /v1/fine-tunes/{id}/cancel |
| PASS | invoke | together_delete_file (required args) -> DELETE /v1/files/{id} |
| PASS | invoke | together_delete_file (full args) -> DELETE /v1/files/{id} |
| PASS | reliability | 429 then success: retried with Retry-After, succeeds |
| PASS | reliability | 503 x2 then success: exponential backoff recovers |
| PASS | reliability | persistent 500: structured upstream_error, retryable, bounded retries |
| PASS | reliability | persistent 429: structured rate_limited error with hint |
| PASS | reliability | 404: structured not_found error, no retry |
| PASS | reliability | non-idempotent write (together_create_chat_completion) NOT retried on 5xx (no duplicate side effects) |
| PASS | reliability | non-idempotent write retried on 429 (request was rejected) |
| PASS | reliability | slow upstream: request timeout -> structured timeout error |
| PASS | validation | missing required args rejected locally (no upstream call) |
| PASS | validation | unknown args rejected (additionalProperties=false) |
| PASS | auth | bad credentials -> auth_error naming env vars, not retried |
| PASS | auth | missing credentials -> auth_missing before any upstream call |
| PASS | safety | write tool call refused in read-only mode (no upstream call) |
| PASS | transport | HTTP /healthz responds |
| PASS | transport | HTTP /mcp without bearer token -> 401 |
| PASS | transport | Streamable HTTP: initialize + tools/list + tools/call |
