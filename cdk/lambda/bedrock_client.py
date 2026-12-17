"""Model runtime for the agent loop: Amazon Bedrock (default) or the Anthropic API.

Set MODEL_PROVIDER=anthropic (plus ANTHROPIC_API_KEY) to run the same loop on the Claude API.
Both expose converse() with the Bedrock Converse request and response shape.
"""

import os

PROVIDER = os.environ.get('MODEL_PROVIDER', 'bedrock').strip().lower()
REGION = os.environ.get('AWS_REGION', 'us-east-1')

if PROVIDER == 'anthropic':
    from anthropic_adapter import AnthropicConverseAdapter

    runtime = AnthropicConverseAdapter()
    GEN_MODEL_ID = runtime.model_id
elif PROVIDER == 'bedrock':
    import boto3

    GEN_MODEL_ID = os.environ.get('GEN_MODEL_ID', 'us.anthropic.claude-haiku-4-5-20251001-v1:0')
    runtime = boto3.client('bedrock-runtime', region_name=REGION)
else:
    raise ValueError(f"MODEL_PROVIDER must be 'bedrock' or 'anthropic', got {PROVIDER!r}")
