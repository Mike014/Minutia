import json

import httpx
import keyring
import pytest

from src import summarize
from src.summarize import NotesService, OpenRouter, to_markdown

NOTES = {
    "titolo": "Budget Q1",
    "riassunto": "Si è discusso il budget.",
    "punti_chiave": ["Budget approvato", ""],
    "decisioni": ["Spendere 10k"],
    "azioni": [{"chi": "Marco", "cosa": "Preparare slide", "entro": "venerdì"}, {"chi": "x", "cosa": ""}],
    "domande_aperte": [],
}


def test_markdown_sections():
    md = to_markdown(NOTES)
    assert md.startswith("# Budget Q1\n")
    assert "## Punti chiave\n- Budget approvato\n" in md
    assert "## Decisioni\n- Spendere 10k" in md
    assert "- [ ] **Marco**: Preparare slide _(entro venerdì)_" in md
    assert "Domande aperte" not in md  # empty section omitted
    assert "- \n" not in md  # blank items dropped
    assert md.count("- [ ]") == 1  # action without "cosa" dropped


def test_markdown_tolerates_garbage():
    md = to_markdown({"punti_chiave": "non una lista", "azioni": ["x", None]})
    assert md.startswith("# Riunione")


def _fake_post(content, capture):
    def post(url, headers, json, timeout, **kw):  # noqa: A002
        capture.update(url=url, headers=headers, body=json)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]}, request=httpx.Request("POST", url))

    return post


def test_chat_json_parses_and_sends_expected_request(monkeypatch):
    keyring.set_password("Minutia", "openrouter-api-key", "k")
    cap = {}
    monkeypatch.setattr(summarize.httpx, "post", _fake_post('{"a": 1}', cap))
    assert OpenRouter().chat_json("sys", "user") == {"a": 1}
    assert cap["url"].endswith("/chat/completions")
    assert cap["headers"]["Authorization"] == "Bearer k"
    assert cap["body"]["response_format"] == {"type": "json_object"}


def test_chat_json_extracts_json_from_wrapped_text(monkeypatch):
    keyring.set_password("Minutia", "openrouter-api-key", "k")
    monkeypatch.setattr(summarize.httpx, "post", _fake_post('Ecco:\n```json\n{"a": 2}\n```', {}))
    assert OpenRouter().chat_json("s", "u") == {"a": 2}


def test_chat_json_without_key_raises(monkeypatch):
    pass  # no key in the (empty) test keyring
    with pytest.raises(RuntimeError, match="Chiave OpenRouter"):
        OpenRouter().chat_json("s", "u")


def test_http_error_propagates(monkeypatch):
    keyring.set_password("Minutia", "openrouter-api-key", "k")

    def post(url, **kw):
        return httpx.Response(500, json={"error": "boom"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(summarize.httpx, "post", post)
    with pytest.raises(httpx.HTTPStatusError):
        OpenRouter().chat_json("s", "u")


@pytest.mark.parametrize("status,text", [(401, "rifiutato la chiave"), (402, "Credito"), (429, "Troppe richieste")])
def test_common_errors_have_clear_messages(monkeypatch, status, text):
    keyring.set_password("Minutia", "openrouter-api-key", "k")
    monkeypatch.setattr(
        summarize.httpx, "post", lambda url, **kw: httpx.Response(status, json={}, request=httpx.Request("POST", url))
    )
    with pytest.raises(RuntimeError, match=text):
        OpenRouter().chat_json("s", "u")


def test_generate_masks_before_sending_and_unmasks_result(monkeypatch):
    keyring.set_password("Minutia", "openrouter-api-key", "k")
    cap = {}

    def post(url, headers, json, timeout, **kw):  # noqa: A002
        cap["prompt"] = json["messages"][1]["content"]
        token = next(t for t in cap["prompt"].split() if t.startswith("[EMAIL_"))
        token = token.rstrip(".,")
        reply = {"titolo": "Contatto", "riassunto": f"Scrivere a {token}.", "azioni": [{"chi": "Io", "cosa": f"mail a {token}"}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": __import__("json").dumps(reply)}}]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(summarize.httpx, "post", post)
    title, md, privacy = NotesService().generate("[00:00] Altri: la mail è anna@acme.it grazie", "chiamare 333 7654321")
    assert "anna@acme.it" not in cap["prompt"]
    assert "333 7654321" not in cap["prompt"]
    assert "Appunti presi a mano" in cap["prompt"]
    assert "anna@acme.it" in md  # restored locally
    assert title == "Contatto"
    assert privacy
