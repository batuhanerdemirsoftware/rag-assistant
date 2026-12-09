"""Secure RAG assistant: citations, a hallucination guard, document-level access control."""

import os

# onnxruntime >= 1.2x ships Microsoft "1DS" usage telemetry that, by default, opens an
# HTTPS connection when a model session is created (verified with tcpdump, see
# SECURITY.md). Opt out before any module can import onnxruntime: the models run
# locally precisely so that nothing leaves the machine.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

__version__ = "0.2.0"
