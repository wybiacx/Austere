from __future__ import annotations

from app.cli import build_parser


def test_austere_cli_resume_defaults_to_latest():
    args = build_parser().parse_args(["--resume"])

    assert args.resume == "latest"


def test_austere_cli_resume_accepts_run_id():
    args = build_parser().parse_args(["--resume", "run-123"])

    assert args.resume == "run-123"

