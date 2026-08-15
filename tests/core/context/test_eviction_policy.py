from __future__ import annotations

from austere.core.artifacts import ArtifactRef
from austere.core.context.eviction import (
    EVICTION_MIN_CHARS,
    EvictionRecord,
    is_eviction_eligible,
    stub_tool_observation,
)
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm.messages import tool_observation_content
from austere.core.persistence.codec import _decode_history_item, _encode_history_item
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import PersistedToolOutput
from tests.helpers.context_eviction import (
    BIG_TEXT,
    SMALL_TEXT,
    _observation,
    _store_with,
)


def test_eligibility_requires_tool_result_at_min_chars():
    _, items = _store_with(
        ("user", "hello " + BIG_TEXT),
        ("tool", _observation(SMALL_TEXT)),
        ("tool", _observation(BIG_TEXT)),
    )
    assert not is_eviction_eligible(items[0])  # MESSAGE,再大也不合格
    assert not is_eviction_eligible(items[1])  # 小结果受保护
    assert is_eviction_eligible(items[2])


def test_eligibility_ignores_artifact_lines_so_stubs_stay_below_line():
    # 合格线只看 result.text:stub 也只替换 text、保留 artifact 行。若计入
    # artifact 行,artifact 撑线的条目 stub 后仍合格且 stub 投影更大,
    # flip-once 失效。
    def _with_artifacts(observation: ToolObservation) -> ToolObservation:
        for i in range(60):
            observation.result.artifacts.append(
                ArtifactRef(id=f"a{i}", name=f"shot-{i}.png", uri=f"austere://artifacts/shot-{i}.png")
            )
        return observation

    artifact_heavy = _with_artifacts(_observation("captured screenshots, see artifacts"))
    store = HistoryStore()
    store.append_tool_observation(artifact_heavy)
    item = next(store.items())
    assert len(tool_observation_content(artifact_heavy)) >= EVICTION_MIN_CHARS  # 投影确实超线
    assert not is_eviction_eligible(item)  # 但 text 短 → 不合格(stub 帮不上忙)

    # flip-once 回归:大 text + artifact 的合格条目,stub 后必然跌破合格线
    big = _with_artifacts(_observation(BIG_TEXT))
    store2 = HistoryStore()
    store2.append_tool_observation(big)
    assert is_eviction_eligible(next(store2.items()))
    store3 = HistoryStore()
    store3.append_tool_observation(stub_tool_observation(big))
    assert not is_eviction_eligible(next(store3.items()))


def test_stub_is_deterministic_and_preserves_pairing_fields():
    observation = _observation(BIG_TEXT, exit_code=0)
    stub_a = stub_tool_observation(observation)
    stub_b = stub_tool_observation(observation)
    assert stub_a.result.text == stub_b.result.text  # 确定性,无时间戳
    assert stub_a.tool_call_id == observation.tool_call_id
    assert stub_a.tool_name == observation.tool_name
    assert stub_a.arguments == observation.arguments
    assert stub_a.invocation_id == observation.invocation_id
    assert stub_a.result.status == "ok"
    assert stub_a.result.exit_code == 0
    assert "bash" in stub_a.result.text
    assert f"original_chars={len(BIG_TEXT)}" in stub_a.result.text
    assert len(stub_a.result.text) < EVICTION_MIN_CHARS
    # 原 observation 不被 mutate
    assert observation.result.text == BIG_TEXT


def test_stub_points_at_persisted_uri_when_available():
    persisted = PersistedToolOutput(
        path="/runs/r1/objects/x", uri="austere://tool-output/x", chars=90000, sha256="deadbeef"
    )
    stub = stub_tool_observation(_observation(BIG_TEXT, persisted=persisted))
    assert "austere://tool-output/x" in stub.result.text
    assert "read_file" in stub.result.text


def test_stub_gives_degraded_guidance_without_uri():
    stub = stub_tool_observation(_observation(BIG_TEXT))
    assert "austere://" not in stub.result.text
    assert "re-run the tool" in stub.result.text


def test_stub_points_at_subagent_uri():
    # 同步 explore 落盘的形状:URI 指向 subagent 命名空间(sha256 留空)。
    # stub 必须照样给出 read_file 恢复指引,而不是引导重跑一整个子 run。
    persisted = PersistedToolOutput(
        path="/runs/r1/subagents/aaaabbbbcccc.md",
        uri="austere://subagent/aaaabbbbcccc.md",
        chars=5000,
        sha256="",
    )
    stub = stub_tool_observation(_observation(BIG_TEXT, tool_name="explore", persisted=persisted))
    assert "austere://subagent/aaaabbbbcccc.md" in stub.result.text
    assert "read_file" in stub.result.text
    assert "re-run the tool" not in stub.result.text


def test_stub_keeps_artifacts_for_projection():
    observation = _observation(BIG_TEXT)
    observation.result.artifacts.append(ArtifactRef(id="a1", name="report.txt", kind="file"))
    stub = stub_tool_observation(observation)
    assert stub.result.artifacts == observation.result.artifacts
    assert "report.txt" in tool_observation_content(stub)


def test_record_content_roundtrip():
    record = EvictionRecord(floor_item_id="f1", reason="manual", evicted_count=3, tokens_saved=4500)
    assert EvictionRecord.from_content(record.to_content()) == record
    assert EvictionRecord.from_content(None) is None
    assert EvictionRecord.from_content({"floor_item_id": "", "reason": "auto"}) is None
    assert EvictionRecord.from_content({"floor_item_id": "f", "reason": "bogus"}) is None


def test_eviction_item_survives_codec_roundtrip():
    store = HistoryStore()
    record = EvictionRecord(floor_item_id="f1", reason="auto", evicted_count=2, tokens_saved=800)
    store.append_eviction(record.to_content())
    item = next(store.items())
    decoded = _decode_history_item(_encode_history_item(item))
    assert decoded.kind == HistoryItemKind.EVICTION
    assert decoded.id == item.id
    assert EvictionRecord.from_content(decoded.content) == record
