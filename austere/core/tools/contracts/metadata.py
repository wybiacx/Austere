"""Shared metadata keys for tool results and audit-adjacent state."""

from __future__ import annotations

POLICY_DECISION = "policy_decision"
POLICY_REASON = "policy_reason"
POLICY_RULE = "policy_rule"

APPROVAL_APPROVED = "approval_approved"
APPROVAL_REASON = "approval_reason"
APPROVAL_FEEDBACK = "approval_feedback"

PREFLIGHT_STATUS = "preflight_status"
ROLLBACK_NO_CHANGE = "rollback_no_change"

OUTPUT_TRUNCATED_FOR_CONTEXT = "output_truncated_for_context"
VISIBLE_OUTPUT_CHARS = "visible_output_chars"
FULL_OUTPUT_URI = "full_output_uri"
FULL_OUTPUT_PATH = "full_output_path"
FULL_OUTPUT_CHARS = "full_output_chars"
FULL_OUTPUT_SHA256 = "full_output_sha256"
FULL_OUTPUT_PERSIST_ERROR = "full_output_persist_error"
TRUNCATION_LINE = "truncation_line"
TRUNCATION_COLUMN = "truncation_column"
CONTINUE_READ_OFFSET = "continue_read_offset"

WEB_FETCH_FULL_CONTENT = "web_fetch_full_content"
WEB_FETCH_CONTENT_TRUNCATED = "web_fetch_content_truncated"

EXECUTION_OUTPUT = "execution_output"
BACKGROUND_STATUS = "background_status"

TOOL_CATEGORY = "category"
OUTPUT_PERSISTENCE_KIND = "output_persistence_kind"
OUTPUT_PERSISTENCE_FOREGROUND = "foreground"
OUTPUT_PERSISTENCE_BACKGROUND = "background"
OUTPUT_PERSISTENCE_WEB_FETCH = "web_fetch"
