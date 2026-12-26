"""Termination states of the focus loop must record what actually happened."""

from mcs import RequestBudget
from mcs.core.errors import MemoryShuttingDown
from mcs_agent import create_agent
from tests.graph_helpers import action, company, counter, provider


def _agent(tmp_path, answer, traces):
    agent = create_agent(
        str(tmp_path / "g.db"),
        llm=provider(answer),
        budget=RequestBudget(counter=counter),
        on_trace=traces.append,
    )
    text, data = company(1)
    agent.memory.ingest(text, doc="company", data=data)
    return agent


def test_explicit_finish_marker_is_recorded_as_finish(tmp_path):
    responses = [action("search", query="公司甲", kind="entity"), {"content": "Yes [R1]\nFINISH"}]
    traces = []
    agent = _agent(tmp_path, lambda req: responses.pop(0), traces)
    try:
        assert agent.chat("公司甲在哪") == "Yes [R1]"
        assert traces[0].termination == "finish"
        assert traces[0].used_refs == ["R1"]
    finally:
        agent.memory.shutdown()


def test_shutting_down_during_a_tool_call_publishes_its_trace(tmp_path):
    responses = [action("search", query="公司甲", kind="entity"), {"content": "unused"}]
    traces = []
    agent = _agent(tmp_path, lambda req: responses.pop(0), traces)

    def closing(*args, **kwargs):
        raise MemoryShuttingDown("closing")

    agent.memory.search = closing
    try:
        reply = agent.chat("公司甲在哪")
        assert "记忆服务正在关闭" in reply
        assert traces[0].termination == "shutting_down"
        assert len(responses) == 1  # no further model turn was requested
    finally:
        agent.memory.shutdown()
