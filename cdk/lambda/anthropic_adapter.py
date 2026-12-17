"""Run the agent loop on the Anthropic API (Claude Messages API) instead of Amazon Bedrock.

AnthropicConverseAdapter has the same converse() call shape as the Bedrock runtime client, so
agent_loop.py stays provider-agnostic: transcripts, tool calls, and the confirmation gate all keep
the Bedrock Converse message format, and this module translates each request and response.

Differences from the Bedrock path:
- The Messages API no longer accepts temperature/top_p/top_k, so inferenceConfig sampling values
  are dropped and the model's default sampling is used.
- The Anthropic SDK is imported lazily, so the Bedrock deployment needs no extra package.
"""

from __future__ import annotations

import json
import os
import time

DEFAULT_ANTHROPIC_MODEL = 'claude-haiku-4-5-20251001'

_STOP_REASONS = {
    'end_turn': 'end_turn',
    'tool_use': 'tool_use',
    'max_tokens': 'max_tokens',
    'stop_sequence': 'stop_sequence',
    'refusal': 'content_filtered',
}


def _json_default(value):
    # DynamoDB rows can carry Decimal and other non-JSON types.
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


# ---------------------------------------------------------------- request: Bedrock -> Anthropic

def _tool_result_content(parts: list) -> str:
    texts = []
    for part in parts or []:
        if 'json' in part:
            texts.append(json.dumps(part['json'], default=_json_default))
        elif 'text' in part:
            texts.append(part['text'])
    return '\n'.join(texts) if texts else '(empty result)'


def to_anthropic_content(blocks: list) -> list:
    out = []
    for block in blocks:
        if 'text' in block:
            if block['text']:
                out.append({'type': 'text', 'text': block['text']})
        elif 'toolUse' in block:
            tu = block['toolUse']
            out.append({'type': 'tool_use', 'id': tu['toolUseId'], 'name': tu['name'], 'input': tu.get('input') or {}})
        elif 'toolResult' in block:
            tr = block['toolResult']
            item = {
                'type': 'tool_result',
                'tool_use_id': tr['toolUseId'],
                'content': _tool_result_content(tr.get('content')),
            }
            if tr.get('status') == 'error':
                item['is_error'] = True
            out.append(item)
        else:
            raise ValueError(f'unsupported Converse content block: {sorted(block)}')
    return out


def to_anthropic_request(model_id: str, system=None, messages=None, toolConfig=None, inferenceConfig=None) -> dict:
    inference = inferenceConfig or {}
    request = {
        'model': model_id,
        'max_tokens': int(inference.get('maxTokens', 1024)),
        'messages': [
            {'role': m['role'], 'content': to_anthropic_content(m['content'])} for m in (messages or [])
        ],
    }
    system_text = '\n\n'.join(b['text'] for b in (system or []) if b.get('text'))
    if system_text:
        request['system'] = system_text
    tools = [
        {
            'name': t['toolSpec']['name'],
            'description': t['toolSpec'].get('description', ''),
            'input_schema': t['toolSpec']['inputSchema']['json'],
        }
        for t in (toolConfig or {}).get('tools', [])
        if 'toolSpec' in t
    ]
    if tools:
        request['tools'] = tools
    if inference.get('stopSequences'):
        request['stop_sequences'] = list(inference['stopSequences'])
    return request


# ---------------------------------------------------------------- response: Anthropic -> Bedrock

def _get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def to_converse_response(message, latency_ms: int = 0) -> dict:
    content = []
    for block in _get(message, 'content', []) or []:
        kind = _get(block, 'type')
        if kind == 'text':
            content.append({'text': _get(block, 'text', '')})
        elif kind == 'tool_use':
            content.append(
                {'toolUse': {'toolUseId': _get(block, 'id'), 'name': _get(block, 'name'), 'input': _get(block, 'input') or {}}}
            )
        # Other block types (e.g. thinking) are not part of the Converse transcript; skip them.
    if not content:
        content.append({'text': ''})

    usage = _get(message, 'usage')
    input_tokens = int(_get(usage, 'input_tokens', 0) or 0)
    output_tokens = int(_get(usage, 'output_tokens', 0) or 0)
    stop = _get(message, 'stop_reason') or 'end_turn'
    return {
        'output': {'message': {'role': 'assistant', 'content': content}},
        'stopReason': _STOP_REASONS.get(stop, stop),
        'usage': {'inputTokens': input_tokens, 'outputTokens': output_tokens, 'totalTokens': input_tokens + output_tokens},
        'metrics': {'latencyMs': latency_ms},
    }


# ---------------------------------------------------------------- client

class AnthropicConverseAdapter:
    """Drop-in for boto3's bedrock-runtime client, limited to converse()."""

    def __init__(self, client=None, model_id: str | None = None):
        if client is None:
            import anthropic  # lazy: only needed when MODEL_PROVIDER=anthropic

            client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self._client = client
        self.model_id = model_id or os.environ.get('ANTHROPIC_MODEL_ID', DEFAULT_ANTHROPIC_MODEL)

    def converse(self, modelId=None, system=None, messages=None, toolConfig=None, inferenceConfig=None, **_ignored):
        request = to_anthropic_request(self.model_id, system, messages, toolConfig, inferenceConfig)
        start = time.perf_counter()
        message = self._client.messages.create(**request)
        return to_converse_response(message, int((time.perf_counter() - start) * 1000))
