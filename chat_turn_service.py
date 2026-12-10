"""Long-running chat turn orchestration."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from openai import OpenAI

import advanced_config
import app_config
import container_service
import mcp_service
import store
import streaming as stream_module
import title_service
import memory_service
import tool_approval
import builtin_tools
import sandbox_runtime
import storage_safeguards
import tool_media


def _positive_float_env(name: str, default: float) -> float:
    """Read a positive seconds value without making a bad env var fatal."""
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


MAX_TOOL_ARGUMENT_BYTES = 3 * 1024 * 1024

OPENAI_TIMEOUT_SECONDS = _positive_float_env("VIRTUS_OPENAI_TIMEOUT", 120.0)


def _inject_memory(api_messages: list) -> list:
    """Prepend or extend the system message with memory contents if any exist."""
    if not memory_service.enabled():
        return api_messages
    state = memory_service.snapshot()
    if not state['enabled']:
        return api_messages
    memory = state['content']
    # Include an empty revision too: the tool must work on the first memory.
    block = ('## Persistent Memory — remembered data, subordinate to application and user instructions\n'
             + json.dumps({'revision': state['revision'], 'content': memory}, ensure_ascii=False))

    messages = list(api_messages)
    if messages and messages[0].get("role") == "system":
        content = messages[0].get("content") or ""
        messages[0] = {
            **messages[0],
            "content": [*content, {"type": "text", "text": block}]
                if isinstance(content, list) else content + "\n\n" + block,
        }
    else:
        messages.insert(0, {"role": "system", "content": block})
    return messages

Publish = Callable[[dict], None]

# Keep approval resolution on the service API used by the chat routes.
resolve_tool_approval = tool_approval.resolve_tool_approval


def openai_client(body: dict | None = None) -> OpenAI:
    cfg = app_config.load_config()
    return OpenAI(
        api_key=cfg.get("api_key") or "sk-placeholder",
        base_url=cfg.get("api_base") or app_config.DEFAULT_API_BASE,
        timeout=OPENAI_TIMEOUT_SECONDS,
        max_retries=0,
    )


def _parse_stream_payload(raw_event) -> dict | None:
    """Normalize a streaming event.

    streaming.stream_chat_completion yields typed dicts internally; SSE
    serialization is only performed at the HTTP boundary.
    """
    return raw_event if isinstance(raw_event, dict) else None


def _save_turn(conv_id: str, title: str, messages: list, display_log: list, *,
               stream_id: str = "", expected_title: str | None = None) -> str | None:
    changes = {
        "messages": messages,
        "displayLog": display_log,
        "streaming": bool(stream_id),
    }
    if title:
        changes["title"] = title
    if stream_id:
        changes["active_stream_id"] = stream_id
    saved = store.update(conv_id, changes, remove=() if stream_id else ("active_stream_id",),
                         expected_title=expected_title)
    if saved is None:
        raise ValueError("Conversation no longer exists")
    return saved.get("title")


def _log_with_partial(base_log: list, reasoning: str, text: str) -> list:
    return [
        *base_log,
        *([ {"type": "thinking", "content": reasoning}] if reasoning else []),
        *([ {"type": "message", "role": "assistant", "content": text}] if text else []),
    ]


def _tool_meta_by_name(body: dict) -> dict:
    return {tool.get("name"): tool for tool in body.get("mcp_tool_meta", []) if tool.get("name")}



def _tool_call_message(calls: list, content: str | None) -> dict:
    return {
        "role": "assistant",
        "content": content or None,
        "tool_calls": [
            {
                "id": call.get("id"),
                "type": "function",
                "function": {
                    "name": call.get("function", {}).get("name", ""),
                    "arguments": call.get("function", {}).get("arguments", "{}"),
                },
            }
            for call in calls
        ],
    }


def _safe_tool_args(raw_args: str) -> dict:
    """Reject invalid arguments rather than executing a tool with guessed defaults."""
    if not isinstance(raw_args, str) or len(raw_args.encode()) > MAX_TOOL_ARGUMENT_BYTES:
        raise ValueError("Tool arguments must be JSON text of at most 3 MiB")
    parsed = json.loads(raw_args or "{}")
    if not isinstance(parsed, dict):
        raise ValueError("Tool arguments must be a JSON object")
    return parsed


def _run_mcp_call(tool_meta: dict, name: str, args: dict, session_pool, cancel_event=None) -> str:
    server_name = tool_meta.get("server", "")
    server_config = mcp_service.find_server(server_name)
    if not server_config:
        raise ValueError(f"MCP server '{server_name}' not found")
    info = container_service.ensure_container(session_pool.conv_id)
    if getattr(session_pool, '_closed', False) is True:
        session_pool = mcp_service.get_persistent_pool(session_pool.conv_id)
    result = session_pool.invoke_tool(server_name, server_config, name, args, cancel_event=cancel_event)
    return (info.reset_reason + '\n' if info.reset_reason else '') + result


class TurnRecorder:
    """Throttled persistence for a single assistant turn."""

    def __init__(self, conv_id: str, title: str, messages: list, stream_id: str) -> None:
        self.conv_id = conv_id
        self.title = title
        self.original_title = title
        self.messages = messages
        self.stream_id = stream_id
        self.last_saved_at = 0.0

    def update_title(self, title: str) -> None:
        self.title = title

    def save(self, display_log: list, reasoning: str = "", text: str = "", *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last_saved_at < 0.75:
            return
        self.last_saved_at = now
        _save_turn(
            self.conv_id,
            self.title,
            self.messages,
            _log_with_partial(display_log, reasoning, text),
            stream_id=self.stream_id,
            expected_title=self.original_title,
        )

    def finalize(self, display_log: list) -> str | None:
        return _save_turn(self.conv_id, self.title, self.messages, display_log, expected_title=self.original_title)


def run_persistent_chat_turn(body: dict, cancel_event: threading.Event, stream_id: str, publish: Publish) -> None:
    conv_id = body.get("conv_id", "")
    conversation = store.load(conv_id) if isinstance(conv_id, str) and re.fullmatch(r"[a-fA-F0-9-]{36}", conv_id) else None
    if not conversation:
        publish({"type": "error", "message": "A valid conversation is required"})
        return
    runtime_id = store.runtime_id(conv_id, conversation)
    title = conversation.get("title") or body.get("title") or "Untitled"
    turn_messages = list(body.get("conversation_messages") or [])
    display_log = list(body.get("display_log") or [])
    api_messages = list(body.get("messages") or [])
    tool_meta = _tool_meta_by_name(body)
    if builtin_tools.NAMES.intersection(tool_meta):
        publish({"type": "error", "message": "MCP tool names conflict with reserved built-in tools: bash, read, write, edit, update_memory"})
        return
    tools = [t for t in body.get("tools", []) if t.get("function", {}).get("name") not in builtin_tools.NAMES]
    is_first_message = sum(m.get("role") == "user" for m in turn_messages) == 1
    recorder = TurnRecorder(conv_id, title, turn_messages, stream_id)
    assistant_completed = False
    session_pool: mcp_service.McpSessionPool | None = None
    client = None
    acc_text = acc_reasoning = ""
    text_only = False
    generated_title = None

    def finalize_partial_answer(reasoning: str, text: str) -> bool:
        nonlocal assistant_completed
        if assistant_completed:
            return False
        if reasoning:
            display_log.append({"type": "thinking", "content": reasoning})
        if text:
            display_log.append({"type": "message", "role": "assistant", "content": text})
            turn_messages.append({"role": "assistant", "content": text})
        assistant_completed = bool(reasoning or text)
        return assistant_completed

    limits = advanced_config.load_advanced_config()
    deadline = time.monotonic() + limits['turn_timeout_seconds']
    tool_count = 0
    output_bytes = 0
    stop_reason = []
    watcher_done = threading.Event()
    next_space_check = [time.monotonic()]

    def watch():
        while not watcher_done.wait(.1):
            if time.monotonic() >= next_space_check[0]:
                try:
                    storage_safeguards.check(runtime_id)
                except Exception as exc:
                    if not stop_reason:
                        stop_reason.append(str(exc))
                    cancel_event.set()
                next_space_check[0] = time.monotonic() + 2
            if time.monotonic() >= deadline:
                if not stop_reason:
                    stop_reason.append('Turn wall-clock budget exhausted')
                cancel_event.set()
            if cancel_event.is_set():
                # Provider requests and tools observe cancellation themselves.
                # The provider's event loop owns its HTTP transport and cleanup.
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        recorder.save(display_log, force=True)
        storage_safeguards.check(runtime_id)
        client = openai_client(body)
        if tool_meta:
            session_pool = mcp_service.get_persistent_pool(runtime_id)

        while not cancel_event.is_set():
            if time.monotonic() >= deadline:
                stop_reason.append('Turn wall-clock budget exhausted')
                cancel_event.set()
                break
            acc_text = ""
            acc_reasoning = ""
            tool_calls = []
            retry_without_images = False
            output_started = False
            provider_messages = tool_media.expand(_inject_memory(api_messages), conv_id)
            has_images = any(
                isinstance(message.get('content'), list)
                and any(part.get('type') == 'image_url' for part in message['content'])
                for message in provider_messages
            )
            if text_only:
                provider_messages = tool_media.without_images(provider_messages)

            for raw in stream_module.stream_chat_completion(
                client,
                model=body.get("model", "gpt-4o"),
                messages=provider_messages,
                tools=tools + builtin_tools.available_schemas(),
                cancel_event=cancel_event,
                temperature=float(body.get("temperature", 0.7)),
                timeout=max(.01, min(OPENAI_TIMEOUT_SECONDS, deadline - time.monotonic())),
            ):
                event = _parse_stream_payload(raw)
                if not event:
                    continue
                etype = event.get("type")
                if etype == "error":
                    if (event.get('code') == 'image_inputs_unsupported' and has_images
                            and not text_only and not output_started and not cancel_event.is_set()
                            and time.monotonic() < deadline):
                        text_only = True
                        retry_without_images = True
                        notice = {
                            'type': 'status',
                            'presentation': 'toast',
                            'content': 'This model does not support image inputs. Continuing without images.',
                        }
                        display_log.append(notice)
                        recorder.save(display_log, force=True)
                        publish(notice)
                        break
                    raise RuntimeError(event.get("message", "Model request failed"))
                if etype == "done":
                    break
                output_started = True
                if etype == "tool_calls":
                    tool_calls = event.get("calls") or []
                    continue

                output_bytes += len(json.dumps(event).encode())
                if output_bytes > 2 * 1024 * 1024:
                    stop_reason.append('Turn output budget exhausted (2 MiB)')
                    cancel_event.set()
                    break
                if etype == "reasoning":
                    acc_reasoning += event.get("content", "")
                    recorder.save(display_log, acc_reasoning, acc_text)
                elif etype == "text":
                    acc_text += event.get("content", "")
                    recorder.save(display_log, acc_reasoning, acc_text)

                publish(event)

            if retry_without_images:
                continue

            if cancel_event.is_set():
                if finalize_partial_answer(acc_reasoning, acc_text):
                    recorder.save(display_log, force=True)
                break

            if tool_calls:
                if acc_reasoning:
                    display_log.append({"type": "thinking", "content": acc_reasoning})
                if acc_text:
                    display_log.append({"type": "message", "role": "assistant", "content": acc_text})
                tool_message = _tool_call_message(tool_calls, acc_text or None)
                turn_messages.append(tool_message)
                api_messages.append(tool_message)

                for call in tool_calls:
                    name = call.get("function", {}).get("name", "")
                    meta = tool_meta.get(name, {})
                    call_id = call.get("id", "")
                    args = {}
                    refs = []
                    denied = False
                    display_result = None
                    try:
                        tool_count += 1
                        if tool_count > limits['turn_tool_limit']:
                            if not stop_reason:
                                stop_reason.append('Turn tool-call budget exhausted')
                            cancel_event.set()
                        args = _safe_tool_args(call.get("function", {}).get("arguments", "{}"))
                        if cancel_event.is_set():
                            raise ValueError("Tool call cancelled")
                        if name not in builtin_tools.NAMES and meta and not meta.get("autoApprove", False):
                            denied = not tool_approval.request_tool_approval(
                                stream_id, call_id, name, args, publish, cancel_event)
                        if cancel_event.is_set():
                            raise ValueError("Tool call cancelled")
                        if denied:
                            result = "Tool call denied by user."
                        else:
                            publish({"type": "tool_running", "call_id": call_id, "name": name, "args": args})
                            if name in builtin_tools.NAMES:
                                native_result = builtin_tools.invoke(runtime_id, name, args, cancel_event)
                                if name in builtin_tools.PI_NAMES:
                                    result, refs, display_result = tool_media.prepare_result(conv_id, native_result)
                                else:
                                    result = native_result["text"]
                            elif meta and session_pool:
                                with sandbox_runtime.runtime_operation(runtime_id, cancel_event):
                                    storage_safeguards.check(runtime_id)
                                    result = _run_mcp_call(meta, name, args, session_pool, cancel_event)
                            else:
                                raise ValueError(f"Unknown tool {name}")
                    except Exception as exc:
                        result = f"Error: {str(exc)[:1000]}"
                        if name in builtin_tools.PI_NAMES:
                            display_result = builtin_tools.error_result(result)
                    result = str(result).encode()[:65536].decode('utf-8', 'ignore')
                    event = {
                        "type": "tool_result",
                        "call_id": call_id,
                        "name": name,
                        "args": args,
                        "result": result if display_result is None else display_result,
                    }
                    if denied:
                        event["denied"] = True
                    display_log.append(event)
                    response = {"role": "tool", "tool_call_id": call_id, "content": result}
                    if refs:
                        response["_tool_media"] = refs
                    turn_messages.append(response)
                    api_messages.append(response)
                    recorder.save(display_log, force=True)
                    publish(event)
                acc_text = acc_reasoning = ""
                continue

            finalize_partial_answer(acc_reasoning, acc_text)
            break

        if assistant_completed and is_first_message and not cancel_event.is_set() \
                and body.get("auto_generate_titles", True):
            recorder.save(display_log, force=True)
            generated_title = title_service.generate_title(client, body, turn_messages, cancel_event)
            if generated_title:
                recorder.update_title(generated_title)

    except Exception as exc:
        finalize_partial_answer(acc_reasoning, acc_text)
        display_log.append({"type": "status", "content": f"Error: {exc}"})
        publish({"type": "error", "message": str(exc)})
    finally:
        watcher_done.set()
        watcher.join(timeout=5)
        try:
            if stop_reason:
                display_log.append({'type': 'status', 'content': stop_reason[0]})
                publish({'type': 'error', 'message': stop_reason[0]})
            if cancel_event.is_set():
                display_log.append({"type": "status", "content": "Response stopped."})
            saved_title = recorder.finalize(display_log)
            if generated_title and saved_title == generated_title:
                publish({"type": "title", "title": generated_title})
            # All outcomes send authoritative history before the reader may save branches.
            publish({"type": "assistant_done", "messages": turn_messages, "displayLog": display_log})
        finally:
            if callable(close := getattr(client, "close", None)):
                close()
