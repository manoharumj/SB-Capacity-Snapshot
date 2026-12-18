"""Tool-calling capacity chat agent.

The legacy `/api/chat` packed the whole dashboard into one system prompt.
This package replaces it with a small agent that answers by calling read-only
tools over the same data, so every number it quotes comes from a tool result.

    context.py  ChatContext: one frozen snapshot of the data the tools read.
    tools.py    Tool schemas + implementations (pure functions of a ChatContext).
    agent.py    Streaming tool loop, guardrails, per-request logging.
"""
