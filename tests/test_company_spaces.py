"""Memory kept apart per company (company_spaces).

One assistant (VECTOR) serves several companies. A session whose id names a
company ("...-c-nolgia") writes and recalls only that company's space and
searches only its read spaces; a company not configured keeps no memory; a
session naming none behaves exactly as before.
"""

from __future__ import annotations

import json

import httpx

from conftest import RecordingApp, make_client
from hermes_gnosis import GnosisMemoryProvider
from hermes_gnosis import _config

COMPANY_SPACES = {
    "bromigos": {"space_id": "vector-bromigos", "user_id": "bromigo",
                 "read_spaces": [{"space_id": "kb-bromigos", "user_id": "kb-bromigos", "label": "kb: Bromigos"}]},
    "nolgia": {"space_id": "vector-nolgia", "user_id": "bromigo",
               "read_spaces": [{"space_id": "kb-nolgia", "user_id": "kb-nolgia", "label": "kb: Nolgia"}]},
}
TOP_READ_SPACES = [{"space_id": "vector", "user_id": "operator", "label": "desktop memory"},
                   {"space_id": "kb-bromigos", "user_id": "kb-bromigos", "label": "kb: Bromigos"}]
# What each space holds: a search, a context read or a list of a space answers its facts.
FACTS = {
    "bromigo": "the owner likes brevity",
    "vector": "desktop note",
    "vector-bromigos": "BROMIGOS SECRET PLAN ships Friday",
    "kb-bromigos": "BROMIGOS kb page",
    "vector-nolgia": "NOLGIA trial email says freee",
    "kb-nolgia": "NOLGIA kb page",
}


class MemoryApp(RecordingApp):
    def __call__(self, request):
        self.requests.append(request)
        body = json.loads(request.content.decode("utf-8") or "{}")
        space = (body.get("scope") or {}).get("space_id")
        fact = FACTS.get(space, "")
        if request.url.path in ("/v1/memories/search", "/v1/memories/list"):
            return httpx.Response(200, json={"results": [{"memory_id": f"m-{space}", "content": fact, "score": 0.9}],
                                             "total": 1, "page": 1, "page_size": 5})
        if request.url.path == "/v1/memory/context":
            return httpx.Response(200, json={"sections": [{"source": "long_term", "content": f"- {fact}"}]})
        if request.url.path == "/v1/memories":
            return httpx.Response(200, json={"results": [{"memory_id": "new"}]})
        return httpx.Response(200, json={"results": []})

    def spaces(self):
        return [json.loads(r.content)["scope"]["space_id"] for r in self.requests if r.content]

    def writes(self):
        return [json.loads(r.content)["scope"]["space_id"] for r in self.requests if r.url.path == "/v1/memories"]


def provider_for(app, session_id, monkeypatch, tmp_path, company_spaces=COMPANY_SPACES, create=None):
    monkeypatch.setattr(_config, "get_hermes_home", lambda: tmp_path)
    for k in ("GNOSIS_SPACE_ID", "GNOSIS_USER_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOSIS_URL", "https://gnosis.test")
    monkeypatch.setenv("GNOSIS_SERVICE_TOKEN", "test-token")
    (tmp_path / "gnosis.json").write_text(json.dumps({
        "space_id": "bromigo", "user_id": "bromigo", "read_spaces": TOP_READ_SPACES,
        "company_spaces": company_spaces, "top_memories": 5}))
    monkeypatch.setattr(GnosisMemoryProvider, "_create_client", create or (lambda self, token=None: make_client(app)))
    provider = GnosisMemoryProvider()
    provider.initialize(session_id)
    return provider


def _join(provider):
    for t in (provider._sync_thread, provider._prefetch_thread, provider._top_memories_thread):
        if t and t.is_alive():
            t.join(timeout=5.0)


def _everything_seen(provider, query="how is it going?"):
    """Every way a turn reads memory: the system prompt, the per-turn recall and the tools."""
    _join(provider)
    seen = [provider.system_prompt_block(), provider.prefetch(query)]
    for tool, args in (("gnosis_search", {"query": query}), ("gnosis_list", {})):
        seen.append(provider.handle_tool_call(tool, args))
    return "\n".join(seen)


def test_nolgia_turn_never_surfaces_a_bromigos_memory(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-0-c-nolgia", monkeypatch, tmp_path)
    seen = _everything_seen(provider)
    provider.handle_tool_call("gnosis_add", {"content": "NOLGIA fact"})
    provider.sync_turn("hi", "hello")
    _join(provider)
    assert "NOLGIA trial email" in seen and "NOLGIA kb page" in seen
    assert "BROMIGOS" not in seen and "brevity" not in seen and "desktop note" not in seen
    assert set(app.spaces()) == {"vector-nolgia", "kb-nolgia"}
    assert app.writes() and set(app.writes()) == {"vector-nolgia"}


def test_bromigos_turn_reads_only_bromigos(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-2-c-bromigos", monkeypatch, tmp_path)
    seen = _everything_seen(provider)
    assert "BROMIGOS SECRET PLAN" in seen and "NOLGIA" not in seen and "desktop note" not in seen
    assert set(app.spaces()) == {"vector-bromigos", "kb-bromigos"}


def test_unknown_company_fails_closed(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-0-c-sandbox", monkeypatch, tmp_path)
    seen = _everything_seen(provider)
    provider.handle_tool_call("gnosis_add", {"content": "x"})
    provider.sync_turn("hi", "hello")
    _join(provider)
    assert app.requests == []
    assert "No memory is kept for sandbox" in seen
    assert "BROMIGOS" not in seen and "NOLGIA" not in seen and "brevity" not in seen


def test_no_company_behaves_as_before(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-0", monkeypatch, tmp_path)
    seen = _everything_seen(provider)
    assert provider._space_id == "bromigo" and provider._read_spaces == TOP_READ_SPACES
    assert "brevity" in seen and "desktop note" in seen
    assert set(app.spaces()) == {"bromigo", "vector", "kb-bromigos"}


def test_switching_company_drops_the_previous_recall(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-0-c-bromigos", monkeypatch, tmp_path)
    _join(provider)
    provider.queue_prefetch("same question")
    _join(provider)
    assert "BROMIGOS" in provider.system_prompt_block()
    provider.on_session_switch("brodec-0123456789abcdef-1-c-nolgia")
    _join(provider)
    block = provider.prefetch("same question")
    assert "NOLGIA trial email" in block and "BROMIGOS" not in block
    assert "BROMIGOS" not in provider.system_prompt_block()
    # Back to no company: the top-level settings again, untouched by the company entries.
    provider.on_session_switch("brodec-0123456789abcdef-0")
    assert provider._space_id == "bromigo" and provider._user_id == "bromigo"
    assert provider._read_spaces == TOP_READ_SPACES


def test_a_session_switch_mid_turn_keeps_the_write_in_its_company(monkeypatch, tmp_path):
    app = MemoryApp()
    provider = provider_for(app, "brodec-0123456789abcdef-0-c-bromigos", monkeypatch, tmp_path)
    _join(provider)
    provider.sync_turn("hi", "hello")
    provider.on_session_switch("brodec-0123456789abcdef-1-c-nolgia")
    _join(provider)
    assert app.writes() == ["vector-bromigos"]


def test_company_spaces_config_is_validated(tmp_path, monkeypatch):
    monkeypatch.setattr(_config, "get_hermes_home", lambda: tmp_path)
    (tmp_path / "gnosis.json").write_text(json.dumps({
        "company_spaces": {
            "nolgia": {"space_id": "vector-nolgia", "extra": 1, "read_spaces": [{"space_id": "kb-nolgia"}, {"nope": 1}]},
            "Bad Slug": {"space_id": "x"},
            "empty": {"space_id": ""},
            "notdict": "x",
        },
        "session_company_pattern": "no-group-here",
    }))
    cfg = _config.load_config()
    assert cfg["company_spaces"] == {"nolgia": {"space_id": "vector-nolgia", "read_spaces": [{"space_id": "kb-nolgia"}]}}
    assert cfg["session_company_pattern"] == _config.DEFAULT_SESSION_COMPANY_PATTERN


def test_custom_session_pattern(monkeypatch, tmp_path):
    app = MemoryApp()
    monkeypatch.setattr(_config, "get_hermes_home", lambda: tmp_path)
    provider = provider_for(app, "nolgia::chat-7", monkeypatch, tmp_path)
    assert provider._space_id == "bromigo"      # default pattern: no company named
    data = json.loads((tmp_path / "gnosis.json").read_text())
    data["session_company_pattern"] = r"^([a-z]+)::"
    (tmp_path / "gnosis.json").write_text(json.dumps(data))
    provider.initialize("nolgia::chat-7")
    assert provider._space_id == "vector-nolgia"


def test_a_company_with_its_own_token_reads_and_writes_with_it_alone(monkeypatch, tmp_path):
    """BROMI-137: NOLGIA's VECTOR reaches kb-nolgia with its own token, so the
    gate can take kb-nolgia away from the shared token."""
    app = MemoryApp()
    used = []
    spaces = {**COMPANY_SPACES, "nolgia": {**COMPANY_SPACES["nolgia"], "token_env": "GNOSIS_NOLGIA_TOKEN"}}
    monkeypatch.setenv("GNOSIS_NOLGIA_TOKEN", "nolgia-token")

    def create(self, token=None):
        used.append(token)
        return make_client(app)

    provider = provider_for(app, "brodec-0123456789abcdef-0-c-nolgia", monkeypatch, tmp_path, company_spaces=spaces, create=create)
    assert used == [None, "nolgia-token"], "the shared client, then NOLGIA's own"
    used.remove(None)
    assert used == ["nolgia-token"]
    nolgia = provider._client
    assert nolgia is not provider._base_client
    provider.on_session_switch("brodec-0123456789abcdef-2-c-bromigos")
    assert provider._client is provider._base_client, "a company without its own token keeps the shared one"
    provider.on_session_switch("brodec-0123456789abcdef-3-c-nolgia")
    assert provider._client is nolgia and used == ["nolgia-token"], "one client per token, made once"


def test_an_empty_company_token_falls_back_to_the_shared_one(monkeypatch, tmp_path):
    app = MemoryApp()
    spaces = {**COMPANY_SPACES, "nolgia": {**COMPANY_SPACES["nolgia"], "token_env": "GNOSIS_NOLGIA_TOKEN"}}
    monkeypatch.delenv("GNOSIS_NOLGIA_TOKEN", raising=False)
    provider = provider_for(app, "brodec-0123456789abcdef-0-c-nolgia", monkeypatch, tmp_path, company_spaces=spaces)
    assert provider._client is provider._base_client
    seen = _everything_seen(provider)
    assert "NOLGIA kb page" in seen


def test_token_env_is_kept_only_as_an_env_var_name():
    kept = _config._company_spaces({"nolgia": {"space_id": "vector-nolgia", "token_env": "GNOSIS_NOLGIA_TOKEN"},
                                    "other": {"space_id": "x", "token_env": "not a name; rm -rf"}})
    assert kept["nolgia"]["token_env"] == "GNOSIS_NOLGIA_TOKEN"
    assert "token_env" not in kept["other"]
