# Missing client TTFT in the matched cross-check

The dry run 5 client summary under
`~/sweeps/night-2026-12-12-dry-run-5/crosscheck/` counts 491 usable TTFT
samples from 512 requests. Its client log contains no per-request error
breakdown. The historical arm cannot be attributed to any one cause
from those files.

| Path | Previous behavior | Result now |
|---|---|---|
| Empty opening text followed by generated text and DONE | The opening event was skipped and the first later text was timed. | Same, with a loopback regression. |
| DONE before any choice with text, including ignored lines, comments, and metadata | The parser raised; send converted it to None. | `stream_done_before_text` |
| Usage-only stream | As above. Token usage alone has no first-token timestamp. | `stream_usage_without_text` |
| Only empty text choices, with or without a usage trailer | As above. Empty choices supply no timestamp. | `stream_empty_text` |
| Choices with omitted/null text, token IDs, or chat deltas | As above. The matched route is `/v1/completions` and measures non-empty string `choices[].text`. The gateway's separate `has_text` also recognizes chat and reasoning fields and is unused by this direct client. | `stream_nontext_choice` |
| EOF before DONE, even after generated text | The parser discarded any partial TTFT and raised; send converted it to None. | `stream_missing_done` or the transport exception type |
| Valid CR-only or multi-line SSE | The direct client split at LF and decoded each data line separately, which could discard a valid completion. | The matched client now uses the shared SSE framer. Both modes retain client TTFT in loopback tests. |
| SSE error object, malformed JSON or invalid framing | Send caught ValueError or a connection error and returned None. | `stream_upstream_error`, `malformed_sse_json`, `invalid_sse`, or the transport exception type |
| Structurally invalid JSON event, choice, text or usage | Some shapes raised uncaught exceptions. Truthy non-string text could count as a token. | `malformed_sse_event` |
| Non-200 HTTP, timeout, transport failure | Send returned None and the arm emitted no per-request log line. | `http_<status>`, `timeout`, or the transport exception type |

The raw TTFT array preserves a null at the request position. The invalid
reason includes category counts. Readiness and warm-up failures invalidate
the arm before dispatching the scored batch. Existing comparison thresholds
are unchanged. Fixtures reproduce exclusions on loopback.
