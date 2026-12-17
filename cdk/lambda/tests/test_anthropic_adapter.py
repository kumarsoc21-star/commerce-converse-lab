"""Tests for the Anthropic API adapter (no network: the Anthropic client is faked)."""

import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import anthropic_adapter as aa  # noqa: E402
from tool_registry import TOOL_CONFIG  # noqa: E402


class FakeMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.replies.pop(0)


def _client(*replies):
    return SimpleNamespace(messages=FakeMessages(replies))


def _msg(content, stop_reason='end_turn', input_tokens=100, output_tokens=20):
    return SimpleNamespace(
        content=[SimpleNamespace(**block) for block in content],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


# ---------------------------------------------------------------- request translation

def test_request_translation_covers_system_tools_and_tool_results():
    messages = [
        {'role': 'user', 'content': [{'text': 'Add the AirPods'}]},
        {'role': 'assistant', 'content': [
            {'text': 'Checking your cart.'},
            {'toolUse': {'toolUseId': 't1', 'name': 'read_cart', 'input': {}}},
        ]},
        {'role': 'user', 'content': [
            {'toolResult': {'toolUseId': 't1', 'content': [{'json': {'result': {'lineCount': 0}}}]}},
        ]},
    ]
    req = aa.to_anthropic_request(
        'claude-haiku-4-5-20251001',
        system=[{'text': 'You are Converse Commerce.'}],
        messages=messages,
        toolConfig=TOOL_CONFIG,
        inferenceConfig={'maxTokens': 800, 'temperature': 0.3},
    )
    assert req['model'] == 'claude-haiku-4-5-20251001'
    assert req['max_tokens'] == 800
    assert req['system'] == 'You are Converse Commerce.'
    assert 'temperature' not in req  # the Messages API no longer accepts sampling parameters
    assert {t['name'] for t in req['tools']} == {t['toolSpec']['name'] for t in TOOL_CONFIG['tools']}
    assert all('input_schema' in t for t in req['tools'])
    assert req['messages'][1]['content'][1] == {'type': 'tool_use', 'id': 't1', 'name': 'read_cart', 'input': {}}
    result = req['messages'][2]['content'][0]
    assert result['type'] == 'tool_result' and result['tool_use_id'] == 't1'
    assert '"lineCount": 0' in result['content']


def test_tool_result_with_decimal_and_error_status():
    from decimal import Decimal

    block = {'toolResult': {'toolUseId': 'x', 'status': 'error', 'content': [{'json': {'price': Decimal('9.99')}}]}}
    out = aa.to_anthropic_content([block])[0]
    assert out['is_error'] is True and '9.99' in out['content']


def test_empty_text_blocks_are_dropped():
    assert aa.to_anthropic_content([{'text': ''}, {'text': 'hi'}]) == [{'type': 'text', 'text': 'hi'}]


# ---------------------------------------------------------------- response translation

def test_response_translation_tool_use():
    msg = _msg(
        [{'type': 'text', 'text': 'Let me search.'},
         {'type': 'tool_use', 'id': 'tu_1', 'name': 'find_products', 'input': {'dept_label': 'Apple'}}],
        stop_reason='tool_use', input_tokens=1200, output_tokens=40,
    )
    resp = aa.to_converse_response(msg)
    assert resp['stopReason'] == 'tool_use'
    assert resp['output']['message']['content'][1] == {
        'toolUse': {'toolUseId': 'tu_1', 'name': 'find_products', 'input': {'dept_label': 'Apple'}}
    }
    assert resp['usage'] == {'inputTokens': 1200, 'outputTokens': 40, 'totalTokens': 1240}


def test_response_skips_non_transcript_blocks():
    resp = aa.to_converse_response(_msg([{'type': 'thinking', 'thinking': '...'}, {'type': 'text', 'text': 'Done.'}]))
    assert resp['output']['message']['content'] == [{'text': 'Done.'}]


# ---------------------------------------------------------------- full loop on the adapter

@patch('agent_loop.dispatch')
def test_agent_loop_runs_on_anthropic_and_holds_writes(mock_dispatch):
    import agent_loop as al

    mock_dispatch.return_value = [{'itemSku': 'APPL-001', 'displayName': 'AirPods Pro (2nd generation)'}]
    fake = _client(
        _msg([{'type': 'tool_use', 'id': 'a1', 'name': 'find_products', 'input': {'keywords': 'AirPods'}}], 'tool_use'),
        _msg([{'type': 'tool_use', 'id': 'a2', 'name': 'place_in_cart', 'input': {'item_sku': 'APPL-001'}}], 'tool_use'),
        _msg([{'type': 'text', 'text': 'Press Confirm to add the AirPods Pro.'}]),
    )
    with patch.object(al, 'runtime', aa.AnthropicConverseAdapter(client=fake)):
        result = al.run_converse_loop('Add AirPods Pro to my cart', shopper_ref='s1', confirm_writes=False)

    phases = [(s['name'], s['phase']) for s in result['toolTrace']]
    assert phases == [('find_products', 'executed'), ('place_in_cart', 'awaiting_confirmation')]
    mock_dispatch.assert_called_once()  # only the read tool ran; the write was held
    assert result['reply'] == 'Press Confirm to add the AirPods Pro.'
    # The third request carried the held-write result back to the model as a tool_result.
    last_user = fake.messages.requests[2]['messages'][-1]
    assert last_user['content'][0]['type'] == 'tool_result'
    assert 'confirmation_required' in last_user['content'][0]['content']
    # Transcript stays in Bedrock Converse format, so the UI and confirm flow are unchanged.
    assert 'toolUse' in result['transcript'][1]['content'][0]


def test_provider_switch(monkeypatch):
    import importlib

    import bedrock_client

    monkeypatch.setenv('MODEL_PROVIDER', 'anthropic')
    monkeypatch.setattr(aa.AnthropicConverseAdapter, '__init__', lambda self, client=None, model_id=None: setattr(self, 'model_id', 'claude-haiku-4-5-20251001'))
    importlib.reload(bedrock_client)
    try:
        assert bedrock_client.PROVIDER == 'anthropic'
        assert bedrock_client.GEN_MODEL_ID == 'claude-haiku-4-5-20251001'
        assert isinstance(bedrock_client.runtime, aa.AnthropicConverseAdapter)
    finally:
        monkeypatch.setenv('MODEL_PROVIDER', 'bedrock')
        importlib.reload(bedrock_client)
