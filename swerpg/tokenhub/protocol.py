"""Validate TokenHub response bodies before forwarding them to a CLI."""
import json


def check_offline_tools(endpoint, request):
    """Only client-executed tools. Reject provider search, MCP and stateful sessions."""
    if request.get("previous_response_id") or request.get("conversation") or request.get("mcp_servers"):
        raise ValueError("Offline solver requires an isolated conversation")
    for tool in request.get("tools", []):
        kind = tool.get("type")
        if endpoint == "messages":
            if (kind in (None, "custom") and tool.get("name") not in (None, "", "WebSearch", "WebFetch")
                    and isinstance(tool.get("input_schema"), dict)):
                continue
        elif kind == "function":
            continue
        elif (endpoint == "responses" and kind == "namespace" and tool.get("name") == "multi_agent_v1"
              and tool.get("tools") and all(t.get("type") == "function" for t in tool["tools"])):
            continue
        raise ValueError(f"Unsupported offline tool type: {kind}")


def inspect_response(endpoint, stream, raw):
    """Return the observed model names, usage and terminal state for api.jsonl."""
    frames = [s[5:].strip() for s in raw.splitlines() if s.startswith(b'data:')] if stream else [raw]
    try:
        events = [json.loads(s) for s in frames if s != b'[DONE]']
    except (ValueError, UnicodeError):
        return set(), {}, 'invalid_json'
    if not events or not all(isinstance(e, dict) for e in events):
        return set(), {}, 'empty_response'
    objects = [o for e in events for o in (e, e.get('message'), e.get('response')) if isinstance(o, dict)]
    names = {o['model'] for o in objects if o.get('model')}
    usage = {}
    for obj in objects:
        if isinstance(obj.get('usage'), dict):
            usage.update(obj['usage'])
        if obj.get('type') in ('error', 'response.failed', 'response.incomplete') or obj.get('error'):
            return names, usage, obj.get('type') if obj.get('type') in ('response.failed', 'response.incomplete') else 'error'
    last = events[-1]
    if endpoint == 'chat/completions':
        choices = [c for e in events for c in e.get('choices', [])]
        reasons = [c['finish_reason'] for c in choices if c.get('finish_reason')]
        finished = bool(reasons) and all(reason in ('stop', 'tool_calls') for reason in reasons)
        if stream:
            finished = finished and frames[-1] == b'[DONE]'
        else:
            finished = finished and any(
                c.get('message', {}).get('content') or c.get('message', {}).get('tool_calls') for c in choices)
        state = 'chat.completed' if finished else 'chat.incomplete'
    elif endpoint == 'responses':
        if stream:
            state = last.get('type')
            if last.get('response', {}).get('status', 'completed') != 'completed':
                state = 'response.incomplete'
        else:
            output = last.get('output')
            valid = (last.get('status') == 'completed' and isinstance(output, list)
                     and any(isinstance(item, dict) and item.get('type') for item in output))
            state = 'response.completed' if valid else 'response.incomplete'
    elif endpoint == 'messages':
        state = last.get('type')
        if not stream and state == 'message' and last.get('stop_reason') and last.get('content'):
            state = 'message_stop'
        elif not stream:
            state = 'message.incomplete'
    else:
        raise ValueError('Unknown endpoint')
    return names, usage, state


def verify_response(endpoint, model, alias, names, state):
    if names and not names <= {model, alias} - {'pending'}:
        raise ValueError('unexpected response model '+str(names))
    if state != {'chat/completions':'chat.completed', 'messages':'message_stop', 'responses':'response.completed'}[endpoint]:
        raise RuntimeError('TokenHub did not complete request: '+str(state))
    if not names:
        raise ValueError('unexpected response model: missing')
