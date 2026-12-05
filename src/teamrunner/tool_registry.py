# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""The built-in tools a toolkeeper may hold in 0.1 (D105, D108).

Each tool declares the guardrails it understands (D77); a guardrail it
does not declare is a validate error. The tools' code comes later; this
is what `validate` needs to know about them.
"""

GENERAL_GUARDRAILS = frozenset({"calls_per_turn", "calls_per_run", "timeout"})

TOOLS: dict[str, frozenset[str]] = {
    "web_search_brave": frozenset({"max_results", "domains", "keep_results"}),
    "read_page": frozenset({"domains", "max_chars", "types"}),
    "read_file": frozenset({"max_chars", "types"}),
    "run_code": frozenset({"network", "paths"}),
    "read_email": frozenset({"mailbox", "max_chars", "only_input"}),
    "save_draft": frozenset({"mailbox", "max_chars", "reply_only"}),
    "about_now": frozenset({"timezone", "fixed"}),  # D176, D184
}

# The kinds of file `types` may list; PDF is the only one in 0.1.
FILE_TYPES = frozenset({"pdf"})


# A connection's tool (`gmail.create_draft`, D171): TeamRunner cannot see inside it, so it
# takes the general guardrails and `arguments` (D180), the only ones it can enforce.
CONNECTION_GUARDRAILS = frozenset({"arguments"})


def is_connection_tool(tool: str) -> bool:
    from .connections import split_tool
    return tool not in TOOLS and split_tool(tool) is not None


def guardrails_of(tool: str) -> frozenset[str]:
    if is_connection_tool(tool):
        return GENERAL_GUARDRAILS | CONNECTION_GUARDRAILS
    return GENERAL_GUARDRAILS | TOOLS[tool]
