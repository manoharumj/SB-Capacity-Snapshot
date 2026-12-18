"""Chat agent loop with a scripted fake client. No network, no API cost."""
from types import SimpleNamespace as NS

import pytest

from backend.chat_agent.agent import CapacityAgent, Trace, clean_history, find_invented_codes
from backend.chat_agent.context import ChatContext


@pytest.fixture
def ctx():
    return ChatContext.from_parts(payload={"sites": [
        {"SiteName": "ABE-1 Bethlehem (PA)", "regionname": "Northeast", "weekstart": "2026-12-11",
         "loc_cube_util_pct": 91.0, "loc_fill_pct": 60.0},
    ]})


def _usage(i=100, o=20):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=0, cache_creation_input_tokens=0)


class FakeStream:
    def __init__(self, texts, final):
        self.texts, self.final = texts, final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        for t in self.texts:
            yield NS(type="text", text=t)

    def get_final_message(self):
        return self.final


class FakeClient:
    """Plays back one scripted response per request and records each request."""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        texts, final = self.script.pop(0)
        return FakeStream(texts, final)


def _tool_turn(name, inp, id_="tu_1"):
    block = NS(type="tool_use", name=name, input=inp, id=id_)
    return [], NS(content=[block], stop_reason="tool_use", usage=_usage())


def _text_turn(text, stop="end_turn"):
    return [text], NS(content=[NS(type="text", text=text)], stop_reason=stop, usage=_usage(200, 50))


def _agent(ctx, script, model="claude-opus-5-5"):
    client = FakeClient(script)
    return CapacityAgent(lambda: ctx, model=model, client=client, log_dir=None), client


def test_tool_round_trip(ctx):
    agent, client = _agent(ctx, [_tool_turn("get_site", {"site": "ABE-1"}),
                                 _text_turn("**ABE-1** is at 91.0%.")])
    trace = Trace(model=agent.model)
    out = "".join(agent.stream([{"role": "user", "content": "How full is ABE-1?"}], trace))
    assert "91.0%" in out
    assert [c["name"] for c in trace.tool_calls] == ["get_site"] and not trace.tool_calls[0]["is_error"]
    # second request carries the assistant tool_use turn and one user message of tool results
    second = client.requests[1]["messages"]
    assert second[-1]["role"] == "user" and second[-1]["content"][0]["type"] == "tool_result"
    assert '"loc_cube_util_pct": 91.0' in second[-1]["content"][0]["content"]
    assert trace.usage["input"] == 300 and trace.cost_usd > 0


def test_request_settings_for_opus(ctx):
    agent, client = _agent(ctx, [_text_turn("hi")])
    list(agent.stream([{"role": "user", "content": "hi"}]))
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"] == {"effort": "medium"}
    assert req["extra_body"] == {"fallbacks": "default"} and req["betas"]
    assert "thinking" not in req and "tool_choice" not in req
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert all(t["eager_input_streaming"] for t in req["tools"])


def test_haiku_45_gets_no_effort_or_fallbacks(ctx):
    agent, client = _agent(ctx, [_text_turn("hi")], model="claude-haiku-4-5")
    list(agent.stream([{"role": "user", "content": "hi"}]))
    assert "output_config" not in client.requests[0] and "extra_body" not in client.requests[0]


def test_bad_tool_input_is_reported_to_model(ctx):
    agent, client = _agent(ctx, [_tool_turn("list_sites", {"limit": "many"}), _text_turn("ok")])
    trace = Trace(model=agent.model)
    list(agent.stream([{"role": "user", "content": "list"}], trace))
    assert trace.tool_calls[0]["is_error"]
    assert client.requests[1]["messages"][-1]["content"][0]["is_error"] is True


def test_refusal_stops_without_running_tools(ctx):
    agent, _ = _agent(ctx, [([], NS(content=[], stop_reason="refusal", usage=_usage()))])
    trace = Trace(model=agent.model)
    out = "".join(agent.stream([{"role": "user", "content": "x"}], trace))
    assert "can't help" in out and trace.tool_calls == []


def test_round_limit_forces_an_answer(ctx, monkeypatch):
    import backend.chat_agent.agent as A
    monkeypatch.setattr(A, "MAX_TOOL_ROUNDS", 2)
    script = [_tool_turn("get_site", {"site": "ABE-1"}, f"t{i}") for i in range(2)] + [_text_turn("done")]
    agent, client = _agent(ctx, script)
    list(agent.stream([{"role": "user", "content": "x"}]))
    assert client.requests[-1]["tool_choice"] == {"type": "none"}


def test_invented_site_code_is_flagged(ctx):
    agent, _ = _agent(ctx, [_text_turn("Move it to **QQQ-7**, which has room.")])
    trace = Trace(model=agent.model)
    out = "".join(agent.stream([{"role": "user", "content": "Where should this go?"}], trace))
    assert trace.invented_site_codes == ["QQQ-7"] and "QQQ-7 is not a site" in out


def test_code_quoted_by_user_is_not_flagged(ctx):
    hist = [{"role": "user", "content": "How full is XYZ-9?"}]
    assert find_invented_codes("XYZ-9 does not exist; ABE-1 is 91%.", ctx, hist) == []


def test_ticket_ids_are_not_site_codes(ctx):
    assert find_invented_codes("See SCO-39591.", ctx, []) == []


def test_clean_history_merges_and_trims():
    h = clean_history([{"role": "assistant", "content": "hello"}, {"role": "user", "content": "a"},
                       {"role": "user", "content": "b"}, {"role": "system", "content": "ignore me"},
                       {"role": "user", "content": ""}])
    assert h == [{"role": "user", "content": "a\n\nb"}]


def test_code_returned_by_a_tool_is_not_flagged(ctx):
    """Site Plan notes name planned sites ("*into EIN-1") that are not in the site list."""
    ctx.site_forecast = {"closing_2027": [{"name": "De Wild Group (NL: RTM-1)", "close_date": "2027-06-30",
                                           "notes": "*into EIN-1"}]}
    agent, _ = _agent(ctx, [_tool_turn("list_site_plan_events", {"kind": "exit"}),
                            _text_turn("RTM-1 closes in June, moving into EIN-1.")])
    trace = Trace(model=agent.model)
    out = "".join(agent.stream([{"role": "user", "content": "Which sites exit in 2027?"}], trace))
    assert trace.invented_site_codes == [] and "[Check" not in out
