"""
Evals for models answering building-code questions through the NEBCC MCP server.

A case is a user's question with a place and a permit date (evals/cases.toml:
section numbers and facts only, never code text). The harness starts the MCP
server over stdio, gives its tools to the model under test (evals/agents.py:
Claude, any OpenAI-compatible endpoint, or a local command), records every tool
call and the final answer, and grades the run (evals/graders.py): checks in code
always, and optionally a model grader through the same backends as extraction.
"""
