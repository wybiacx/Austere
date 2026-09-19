#!/usr/bin/env python3
"""Standalone research graph CLI. Python 3.12+, no third-party dependencies."""

import argparse
import json
import sys
from pathlib import Path

# Also works with an isolated Python interpreter (-I).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_graph import query  # noqa: E402
from research_graph.errors import ResearchError  # noqa: E402
from research_graph.help import field_help  # noqa: E402
from research_graph.model import MAX_GRAPH_BYTES, ResearchGraph  # noqa: E402
from research_graph.render import render_graph  # noqa: E402
from research_graph.schema import DERIVED, MANAGED, RECORDS  # noqa: E402
from research_graph.store import GraphStore, atomic_write, read_json  # noqa: E402
from research_graph.versions import at_revision  # noqa: E402

COLLECTIONS = {
    "node": "nodes",
    "source": "sources",
    "evidence": "evidence",
    "relation": "relations",
    "inference": "inferences",
    "question": "questions",
    "assumption": "assumptions",
    "acceptance": "acceptances",
    "mechanism": "mechanisms",
    "investigation": "investigations",
    "gap": "gaps",
    "task": "tasks",
    "probe": "probes",
    "specification": "specifications",
    "branch": "branches",
    "intervention": "interventions",
    "scenario": "scenarios",
    "computation": "computations",
    "report-record": "reports",
}
VIEWS = ("timeline", "causal", "reasoning")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ResearchError("arguments", message)


def paginated(parser):
    parser.add_argument("--offset", type=int, default=0, help="Zero-based offset in the selected collection.")
    parser.add_argument("--limit", type=int, default=20, help="Page size, 1..100 (default 20).")


def input_file(parser):
    parser.add_argument("--input", required=True, help="UTF-8 JSON file, or - to read JSON from stdin; maximum 8 MiB.")


def mutation(parser):
    parser.add_argument(
        "--expected-revision",
        required=True,
        help="Exact revision from the latest read; conflicts do not change the graph.",
    )
    parser.add_argument("--reason", required=True, help="Why this research judgment or record changed.")


def build_parser():
    parser = Parser(
        description=__doc__,
        epilog="Start with: research.py graph create --help. Each command has focused help. "
        "Outputs are compact JSON; shell approval still applies.",
    )
    parser.add_argument(
        "--root",
        default=".austere/research",
        help="Research directory relative to the current working directory, or an absolute path.",
    )
    groups = parser.add_subparsers(dest="group", required=True)
    graph = groups.add_parser("graph", help="Create, list, summarize, or patch research metadata.").add_subparsers(
        dest="action", required=True
    )
    create = graph.add_parser(
        "create",
        description="Input: title, question, scope and depth (required); as_of and main_claim_ids (optional). "
        'Example: {"title":"Delivery","question":"Why delayed?","scope":"Q3","depth":"standard"}',
    )
    input_file(create)
    create.add_argument("--reason", default="Create research graph")
    paginated(graph.add_parser("list", help="List compact graph metadata; never prints full studies."))
    for action in ("summary", "status"):
        sub = graph.add_parser(
            action,
            help="Main judgments and counts." if action == "summary" else "Target coverage, tasks, gaps and readiness.",
        )
        sub.add_argument("graph_id")
        sub.add_argument("--revision", help="Read an immutable historical snapshot.")
    patch = graph.add_parser(
        "patch",
        description='Patch metadata via {"set":{"title":"New title"}}. Omitted fields are preserved; '
        "use empty as_of/main_claim_ids to clear them.",
    )
    patch.add_argument("graph_id")
    mutation(patch)
    input_file(patch)
    for name, collection in COLLECTIONS.items():
        group = groups.add_parser(name, help=f"Canonical {collection}; use add/patch --help for field contracts.")
        actions = group.add_subparsers(dest="action", required=True)
        schema = RECORDS[collection]
        fields = ", ".join(k for k in schema["properties"] if k not in MANAGED)
        for action in ("get", "list") if collection in DERIVED else ("get", "list", "add", "patch", "retire"):
            description = {
                "get": "Read exactly one canonical record, with graph revision. No visual-only fields.",
                "list": "Read one canonical collection. Includes retired records; does not print other collections.",
                "add": f"Add a new record; never replace an existing ID. Required: {', '.join(schema['required'])}. "
                f"Fields: {fields}. See references/model.md for field semantics.",
                "patch": 'Input: {"set":{"label":"Updated label"},"unset":["detail"]}. '
                "Omitted fields remain unchanged; arrays replace as a whole. "
                "id, kind and managed fields cannot be patched.",
                "retire": "Withdraw this record without reusing its ID; dependents are flagged for review. "
                "Optional successor must exist in the final graph.",
            }[action]
            sub = actions.add_parser(
                action,
                description=description,
                epilog=field_help(collection) if action in {"add", "patch"} else None,
                formatter_class=argparse.RawDescriptionHelpFormatter,
            )
            sub.add_argument("graph_id")
            if action in {"get", "list"}:
                sub.add_argument("--revision")
            if action in {"get", "patch", "retire"}:
                sub.add_argument("id", help="Stable record ID in this collection.")
            if action == "list":
                paginated(sub)
            if action in {"add", "patch", "retire"}:
                mutation(sub)
            if action in {"add", "patch"}:
                input_file(sub)
            if action == "retire":
                sub.add_argument("--superseded-by")
    review = groups.add_parser(
        "review",
        description="Clear review flags only after reassessment. Example: "
        "review GRAPH C1 R2 --expected-revision REV --reason 'Checked replacement source'. "
        "Grounding is still validated.",
    )
    review.add_argument("graph_id")
    review.add_argument("ids", nargs="+")
    mutation(review)
    queries = groups.add_parser("query", help="Focused evidence, chain records, or gaps.").add_subparsers(
        dest="action", required=True
    )
    for name in ("chain", "evidence", "gaps", "tasks", "discriminators", "results"):
        sub = queries.add_parser(
            name,
            description={
                "chain": "Page canonical relations/joint inferences, with all endpoint nodes included. "
                "Focus is one adjacent argument step, never a partial set of joint premises.",
                "evidence": "Direct evidence of one object by default; "
                "--transitive follows premise and argument dependencies, stopping at retired objects. "
                "Direct queries retain historical evidence of retired objects. "
                "Sources belong only to this page's evidence.",
                "gaps": "Page unresolved questions and disputed/refuted/review-needed records.",
                "tasks": "Page recorded tasks, with eligibility and priority available from graph status.",
                "discriminators": "Factual differences between opposite witnesses, or a mechanism-probe requirement.",
                "results": "Live computed results only; --include-stale allows explicit historical inspection.",
            }[name],
        )
        sub.add_argument("graph_id")
        sub.add_argument("--revision")
        paginated(sub)
        if name == "results":
            sub.add_argument("--include-stale", action="store_true")
        if name == "chain":
            sub.add_argument("--view", choices=VIEWS, default="reasoning")
            sub.add_argument("--focus")
        if name == "evidence":
            sub.add_argument("--for", dest="id", required=True)
            sub.add_argument("--transitive", action="store_true")
    history = groups.add_parser("history", help="Latest-first revision reasons and changed IDs; no restore operation.")
    history.add_argument("graph_id")
    history.add_argument("--revision")
    paginated(history)
    batch = groups.add_parser(
        "batch",
        description="Input is an array of add/patch/retire/review operations. "
        'Example: [{"op":"add","collection":"nodes","record":{"id":"N1","kind":"event","label":"Launch"}}]. '
        'Patch uses collection,id,set,unset. Metadata uses collection="metadata". '
        "All operations commit together; same-batch references are allowed.",
    )
    batch.add_argument("graph_id")
    mutation(batch)
    input_file(batch)
    validate = groups.add_parser(
        "validate", help="Validate one stored graph or a canonical JSON file, without changing it."
    )
    target = validate.add_mutually_exclusive_group(required=True)
    target.add_argument("--graph-id")
    target.add_argument("--input")
    imported = groups.add_parser(
        "import", help="Import a canonical schema-version-2 graph; preserve immutable versions, refuse an existing ID."
    )
    input_file(imported)
    render = groups.add_parser(
        "render",
        description="Write an offline snapshot to an explicit path; never opens a browser. "
        "JSON is the complete canonical graph and rejects view/focus. HTML retains the whole graph "
        "with the selected initial view; Markdown/Mermaid project the selected chain.",
    )
    render.add_argument("graph_id")
    render.add_argument("--format", choices=("json", "markdown", "mermaid", "html"), default="html")
    render.add_argument("--view", choices=VIEWS)
    render.add_argument("--focus")
    render.add_argument("--output", required=True)
    render.add_argument("--overwrite", action="store_true")
    render.add_argument("--expected-revision", help="Optionally pin the rendered revision.")
    render.add_argument("--revision")
    render.add_argument("--branch", help="Select a mechanism branch; never merges branches.")
    render.add_argument("--computation", help="Select a computed result.")
    render.add_argument("--stop-reason", choices=("scope_resolved", "limited", "budget"))
    solve = groups.add_parser(
        "solve", help="Enumerate declared finite equations and backgrounds; append a checked computation."
    )
    solve.add_argument("graph_id")
    mutation(solve)
    solve.add_argument("--branch", required=True)
    solve.add_argument("--intervention", required=True)
    solve.add_argument("--outcome", required=True)
    solve.add_argument("--scenario")
    solve.add_argument("--max-checks", type=int, default=10000)
    solve.add_argument("--timeout", type=float, default=10.0)
    report = groups.add_parser("report", help="Commit a versioned answer with a verified stopping reason.")
    report.add_argument("graph_id")
    mutation(report)
    report.add_argument("--stop-reason", required=True, choices=("scope_resolved", "limited", "budget"))
    return parser


def read_input(args):
    if args.input != "-":
        return read_json(args.input)
    data = sys.stdin.buffer.read(MAX_GRAPH_BYTES + 1)
    if len(data) > MAX_GRAPH_BYTES:
        raise ResearchError("too_large", "input exceeds 8 MiB")
    return json.loads(data)


def dispatch(args):
    store = GraphStore(args.root)
    if args.group == "graph" and args.action == "create":
        return store.create(read_input(args), args.reason)
    if args.group == "graph" and args.action == "list":
        rows = [{k: g[k] for k in ("id", "title", "question", "revision")} for g in store.graphs()]
        return {"ok": True, **query.page(rows, args.offset, args.limit)}
    if args.group == "import":
        return store.import_graph(read_input(args))
    if args.group == "validate":
        graph = read_input(args) if args.input else store.load(args.graph_id)
        ResearchGraph(graph).validate()
        return {"ok": True, "graph_id": graph["id"], "revision": graph["revision"]}
    if args.group in COLLECTIONS and args.action in {"add", "patch", "retire"}:
        op = {"op": args.action, "collection": COLLECTIONS[args.group]}
        if args.action == "add":
            op["record"] = read_input(args)
        else:
            op["id"] = args.id
            if args.action == "patch":
                body = read_input(args)
                if not isinstance(body, dict) or set(body) - {"set", "unset"}:
                    raise ResearchError("invalid_operation", "patch input accepts only set and unset")
                op.update(body)
            elif args.superseded_by:
                op["superseded_by"] = args.superseded_by
        return store.update(args.graph_id, args.expected_revision, [op], args.reason)
    if args.group == "graph" and args.action == "patch":
        body = read_input(args)
        if not isinstance(body, dict) or set(body) - {"set", "unset"}:
            raise ResearchError("invalid_operation", "metadata patch accepts only set and unset")
        return store.update(
            args.graph_id, args.expected_revision, [{"op": "patch", "collection": "metadata", **body}], args.reason
        )
    if args.group == "batch":
        return store.update(args.graph_id, args.expected_revision, read_input(args), args.reason)
    if args.group == "solve":
        return store.solve(
            args.graph_id,
            args.expected_revision,
            args.reason,
            branch_id=args.branch,
            intervention_id=args.intervention,
            outcome=args.outcome,
            scenario_id=args.scenario,
            max_checks=args.max_checks,
            timeout=args.timeout,
        )
    if args.group == "report":
        return store.report(args.graph_id, args.expected_revision, args.reason, args.stop_reason)
    graph = store.load(args.graph_id)
    if getattr(args, "revision", None):
        graph = at_revision(graph, args.revision)
    result = {"ok": True, "graph_id": graph["id"], "revision": graph["revision"]}
    if args.group == "review":
        operations = [{"op": "review", "collection": query.record(graph, key)[0], "id": key} for key in args.ids]
        return store.update(args.graph_id, args.expected_revision, operations, args.reason)
    if args.group == "graph":
        if args.action == "status":
            from research_graph.investigation import status

            return {**result, **status(graph)}
        return {**result, **query.summary(graph)}
    if args.group in COLLECTIONS:
        collection = COLLECTIONS[args.group]
        if args.action == "get":
            if args.id not in graph[collection]:
                raise ResearchError(
                    "not_found", "record not found in collection", collection=collection, record_id=args.id
                )
            return {**result, "collection": collection, "record": graph[collection][args.id]}
        return {
            **result,
            "collection": collection,
            **query.page([value for _, value in sorted(graph[collection].items())], args.offset, args.limit),
        }
    if args.group == "query":
        if args.action == "evidence":
            data = query.evidence(graph, args.id, args.transitive, args.offset, args.limit)
        elif args.action == "chain":
            data = query.chain(graph, args.view, args.focus, args.offset, args.limit)
        elif args.action == "gaps":
            data = query.gaps(graph, args.offset, args.limit)
        else:
            from research_graph.investigation import available_results, discriminators

            items = (
                available_results(graph, include_stale=args.include_stale)
                if args.action == "results"
                else discriminators(graph)
                if args.action == "discriminators"
                else list(graph["tasks"].values())
            )
            data = query.page(items, args.offset, args.limit)
        return {**result, **data}
    if args.group == "history":
        return {**result, **query.page(list(reversed(graph["history"])), args.offset, args.limit)}
    if args.expected_revision and args.expected_revision != graph["revision"]:
        raise ResearchError("revision_conflict", "render revision differs", current_revision=graph["revision"])
    if args.format == "json" and (args.view or args.focus or args.branch or args.computation or args.stop_reason):
        raise ResearchError(
            "arguments", "JSON exports the complete graph; view/focus/branch/computation/stop-reason are not supported"
        )
    target = Path(args.output).expanduser().absolute()
    if target.resolve().is_relative_to(store.root):
        raise ResearchError("invalid_path", "reports must be outside the authoritative research directory")
    content = render_graph(
        graph,
        args.format,
        view=args.view or "reasoning",
        focus_id=args.focus,
        branch_id=args.branch,
        computation_id=args.computation,
        stop=args.stop_reason,
    )
    atomic_write(target, content, overwrite=args.overwrite)
    return {**result, "path": str(target), "format": args.format}


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
        print(json.dumps(dispatch(args), ensure_ascii=False, separators=(",", ":")))
        return 0
    except ResearchError as exc:
        error = exc.payload()
    except FileExistsError as exc:
        error = ResearchError(
            "already_exists", "target exists; graph imports never overwrite", path=str(exc.filename)
        ).payload()
    except (ValueError, TypeError, KeyError) as exc:
        error = ResearchError("validation", str(exc)).payload()
    except OSError as exc:
        error = ResearchError("io", str(exc), path=str(exc.filename)).payload()
    except KeyboardInterrupt:
        error = ResearchError(
            "interrupted",
            "Read the current revision before retrying; a completed atomic replace may already be durable.",
        ).payload()
    print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
