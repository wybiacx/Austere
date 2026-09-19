"""One authoritative JSON file per graph; operating-system locks serialize writers."""

import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from research_graph.errors import ResearchError
from research_graph.model import MAX_GRAPH_BYTES, ResearchGraph, prepare_update
from research_graph.operations import change_summary, revise


def read_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_GRAPH_BYTES + 1)
    if len(raw) > MAX_GRAPH_BYTES:
        raise ResearchError("too_large", "input exceeds 8 MiB", path=str(path))
    return json.loads(raw)


def atomic_write(path, content, *, overwrite=False):
    path = Path(path)
    if path.is_symlink():
        raise ResearchError("invalid_path", "output must not be a symlink", path=str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".research-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class GraphStore:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    def path(self, graph_id):
        if not isinstance(graph_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", graph_id):
            raise ResearchError("invalid_id", "invalid graph ID")
        target = self.root / (graph_id + ".json")
        if target.is_symlink():
            raise ResearchError("invalid_path", "graph file must not be a symlink", path=str(target))
        return target

    @contextmanager
    def locked(self):
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / ".lock"
        if target.is_symlink():
            raise ResearchError("invalid_path", "lock must not be a symlink")
        with target.open("a+b") as stream:
            if os.name == "nt":
                import msvcrt

                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise ResearchError("busy", "another writer holds the research directory lock") from exc
                try:
                    yield
                finally:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ResearchError("busy", "another writer holds the research directory lock") from exc
                try:
                    yield
                finally:
                    fcntl.flock(stream, fcntl.LOCK_UN)

    def load(self, graph_id):
        path = self.path(graph_id)
        try:
            graph = read_json(path)
            ResearchGraph(graph).validate()
        except FileNotFoundError as exc:
            raise ResearchError("not_found", "graph does not exist", graph_id=graph_id) from exc
        if graph["id"] != graph_id:
            raise ResearchError("invalid_graph", "file name does not match graph ID", path=str(path))
        return graph

    def graphs(self):
        return [self.load(path.stem) for path in sorted(self.root.glob("*.json"))]

    def create(self, metadata, reason):
        with self.locked():
            graph = prepare_update({}, changes={"metadata": metadata}, reason=reason)["after"]
            self.save(graph, overwrite=False)
            return change_summary(graph)

    def import_graph(self, graph):
        ResearchGraph(graph).validate()
        with self.locked():
            self.save(graph, overwrite=False)
        return change_summary(graph)

    def save(self, graph, *, overwrite):
        ResearchGraph(graph).validate()
        content = json.dumps(graph, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(content.encode("utf-8")) > MAX_GRAPH_BYTES:
            raise ResearchError("too_large", "graph file exceeds 8 MiB")
        atomic_write(self.path(graph["id"]), content, overwrite=overwrite)

    def update(self, graph_id, expected_revision, operations, reason, *, internal=False):
        with self.locked():
            before = self.load(graph_id)
            if before["revision"] != expected_revision:
                raise ResearchError(
                    "revision_conflict",
                    "read the graph before retrying",
                    graph_id=graph_id,
                    current_revision=before["revision"],
                )
            after = revise(before, operations, reason, internal=internal)
            if after["revision"] != before["revision"]:
                self.save(after, overwrite=True)
            return change_summary(after, before)

    def solve(
        self,
        graph_id,
        expected_revision,
        reason,
        *,
        branch_id,
        intervention_id,
        outcome,
        scenario_id=None,
        max_checks=10000,
        timeout=10.0,
    ):
        from research_graph.solver import compute

        graph = self.load(graph_id)
        if graph["revision"] != expected_revision:
            raise ResearchError(
                "revision_conflict", "read the graph before solving", current_revision=graph["revision"]
            )
        result = compute(
            graph, branch_id, intervention_id, outcome, scenario_id, max_checks=max_checks, timeout=timeout
        )
        record = {
            "id": "calc-" + uuid.uuid4().hex[:16],
            "input_revision": expected_revision,
            "investigation_id": graph["investigation_id"],
            "branch_id": branch_id,
            "intervention_id": intervention_id,
            "outcome": outcome,
            "result": result,
        }
        if scenario_id:
            record["scenario_id"] = scenario_id
        changed = self.update(
            graph_id,
            expected_revision,
            [{"op": "add", "collection": "computations", "record": record}],
            reason,
            internal=True,
        )
        return {**changed, "computation_id": record["id"], "result": result}

    def report(self, graph_id, expected_revision, reason, requested_stop):
        from research_graph.answers import build_answer
        from research_graph.schema import COLLECTIONS

        graph = self.load(graph_id)
        if graph["revision"] != expected_revision:
            raise ResearchError("revision_conflict", "read the graph before reporting")
        answer = build_answer(graph, requested_stop)
        record = {
            "id": "report-" + uuid.uuid4().hex[:16],
            "input_revision": expected_revision,
            "stop_reason": answer["stop_reason"],
            "answer": answer,
            "depends_on": [key for collection in COLLECTIONS if collection != "reports" for key in graph[collection]],
        }
        # A report binds the complete snapshot, including open/retired inputs.
        changed = self.update(
            graph_id,
            expected_revision,
            [{"op": "add", "collection": "reports", "record": record}],
            reason,
            internal=True,
        )
        return {**changed, "report_id": record["id"], "answer": answer}
