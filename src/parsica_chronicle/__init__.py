"""Chronicle: durable memory and a shared journal for Codex, GPT Chat, GPT Work, Claude Chat and Claude Code.

One Python service, one SQLite file, nine MCP tools. Sessions on any of the five surfaces read and write the
same journal, so the next one picks up where the last one stopped. See README.md.
"""

__version__ = "1.0.0b2"
