"""Lets Chainlit load with a current OpenTelemetry (Step 10 security fix).

OpenTelemetry < 1.45.2 has two denial-of-service bugs in reading the `traceparent` /
`tracestate` headers of incoming requests (GHSA-xcq7-p3pf-p88h, GHSA-mf5v-w3w3-f6cg), so the
project uses a fixed version. Chainlit → literalai → traceloop-sdk still imports `LogExporter`,
which OpenTelemetry 1.45 renamed to `LogRecordExporter` (same interface). This puts the old name
back before Chainlit is imported. (traceloop also imports `LoggingHandler`, removed in 1.46,
so pyproject.toml keeps OpenTelemetry < 1.46.) traceloop is never switched on here (no
Literal AI key), so nothing else changes. Remove this file once traceloop-sdk imports the new name.
"""

import warnings


def apply() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from opentelemetry.sdk._logs import export

    if not hasattr(export, "LogExporter"):
        export.LogExporter = export.LogRecordExporter


apply()
