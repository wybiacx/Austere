"""Stateless screen forwarding shared by terminal adapters."""

from __future__ import annotations

from austere.app.notices import NoticeView
from austere.app.views import MessagesView, RunsView, StatsView, SummaryView, ToolsView
from austere.tui import screens as static_renderer


class TerminalScreens:
    def print_banner(self, model: str, *, mcp: bool = False, reasoning: str = "default") -> None:
        static_renderer.print_banner(model, mcp=mcp, reasoning=reasoning)

    def print_help(self) -> None:
        static_renderer.print_help()

    def print_messages(self, view: MessagesView) -> None:
        static_renderer.print_messages(view)

    def print_stats(self, view: StatsView) -> None:
        static_renderer.print_stats(view)

    def print_tools(self, view: ToolsView) -> None:
        static_renderer.print_tools(view)

    def print_runs(self, view: RunsView) -> None:
        static_renderer.print_runs(view)

    def print_summary(self, view: SummaryView) -> None:
        static_renderer.print_summary(view)

    def print_notice(self, view: NoticeView) -> None:
        static_renderer.print_notice(view)

    def print_info(self, message: str) -> None:
        static_renderer.print_info(message)

    def print_error(self, message: str) -> None:
        static_renderer.print_error(message)

    def print_blank(self) -> None:
        static_renderer.print_blank()
