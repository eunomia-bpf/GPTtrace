"""Multi-step performance analysis: the model picks one BCC tool at a time,
reads its output, and decides the next step or writes a final report."""
import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional

import openai

# Read-only BCC tools that summarise system behaviour over a time window.
# Each one runs under a hard time limit and is stopped with SIGINT so it
# prints its summary before exiting.
ALLOWED_TOOLS = {
    "biolatency": "Block I/O latency histogram",
    "biosnoop": "Trace each block I/O with latency",
    "cachestat": "Page cache hit/miss statistics",
    "cpudist": "On-CPU time per task histogram",
    "execsnoop": "Trace new processes via exec()",
    "ext4slower": "Trace slow ext4 operations",
    "offcputime": "Off-CPU time by stack",
    "opensnoop": "Trace open() syscalls",
    "profile": "Sample on-CPU stack traces",
    "runqlat": "Run queue (scheduler) latency histogram",
    "runqlen": "Run queue length histogram",
    "syscount": "Count syscalls by type or process",
    "tcplife": "Trace TCP sessions and their lifespan",
    "tcpretrans": "Trace TCP retransmits",
}

SAFE_ARG = re.compile(r"^[A-Za-z0-9_.,:=/-]{1,64}$")
MAX_OUTPUT = 4000
MAX_DURATION = 30

FUNCTIONS = [
    {
        "name": "run_tool",
        "description": "Run one BCC tracing tool for a bounded time and return its output.",
        "parameters": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "enum": sorted(ALLOWED_TOOLS)},
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Extra command-line arguments, e.g. [\"-p\", \"1234\"]",
                },
                "duration": {
                    "type": "integer",
                    "description": f"Seconds to run, 1-{MAX_DURATION}",
                },
                "reason": {"type": "string", "description": "Why this step is next"},
            },
            "required": ["tool", "duration", "reason"],
        },
    },
    {
        "name": "finish",
        "description": "Stop and give the final analysis.",
        "parameters": {
            "type": "object",
            "properties": {"report": {"type": "string"}},
            "required": ["report"],
        },
    },
]

SYSTEM_PROMPT = (
    "You are a Linux performance engineer. Investigate the user's problem one "
    "step at a time. At each step either call run_tool with exactly one tool "
    "from the list, or call finish with a concise report that cites the tool "
    "output you saw. Tools:\n"
    + "\n".join(f"- {name}: {desc}" for name, desc in sorted(ALLOWED_TOOLS.items()))
)


def find_tool(name: str) -> Optional[str]:
    """Return the executable path of a BCC tool, trying the Debian/Ubuntu
    `-bpfcc` name, the plain name and /usr/share/bcc/tools."""
    for candidate in (f"{name}-bpfcc", name):
        path = shutil.which(candidate)
        if path:
            return path
    path = os.path.join("/usr/share/bcc/tools", name)
    return path if os.access(path, os.X_OK) else None


def build_command(call: Dict[str, Any], tool_path: str) -> List[str]:
    """Validate a run_tool call and build the argv. Raises ValueError."""
    tool = call.get("tool")
    if tool not in ALLOWED_TOOLS:
        raise ValueError(f"tool {tool!r} is not in the allowed list")
    args = call.get("args") or []
    if not isinstance(args, list) or not all(
            isinstance(a, str) and SAFE_ARG.match(a) for a in args):
        raise ValueError(f"rejected arguments {args!r}")
    try:
        duration = int(call.get("duration", 5))
    except (TypeError, ValueError) as err:
        raise ValueError("duration must be an integer") from err
    duration = max(1, min(duration, MAX_DURATION))
    cmd = ["timeout", "--signal=INT", "--kill-after=5", str(duration), tool_path, *args]
    if os.geteuid() != 0:
        cmd.insert(0, "sudo")
    return cmd


def run_command(cmd: List[str]) -> str:
    """Run argv (no shell) and return combined, truncated output."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=MAX_DURATION + 15, check=False)
    except (OSError, subprocess.TimeoutExpired) as err:
        return f"error: {err}"
    out = (proc.stdout or "") + (("\nstderr:\n" + proc.stderr) if proc.stderr else "")
    # timeout(1) exits 124 when it stopped the tool, which is the normal case.
    if proc.returncode not in (0, 124, 130):
        out += f"\nexit code {proc.returncode}"
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT // 2] + "\n...[truncated]...\n" + out[-MAX_OUTPUT // 2:]
    return out


def chat(messages: List[Dict[str, Any]], model: str) -> Dict[str, Any]:
    """One model turn with function calling."""
    response = openai.ChatCompletion.create(
        model=model, messages=messages, functions=FUNCTIONS, function_call="auto")
    return response["choices"][0]["message"]


def analyze(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        question: str, max_steps: int = 5, assume_yes: bool = False,
        model: Optional[str] = None,
        chat_fn: Callable[[List[Dict[str, Any]], str], Dict[str, Any]] = chat,
        run_fn: Callable[[List[str]], str] = run_command,
        confirm_fn: Callable[[str], str] = input,
        find_fn: Callable[[str], Optional[str]] = find_tool) -> str:
    """Plan -> run one tool -> feed the output back, up to max_steps tools.
    Returns the final report."""
    model = model or os.getenv("DEFAULT_MODEL", "gpt-3.5-turbo")
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    for step in range(max_steps + 1):
        if step == max_steps:
            messages.append({"role": "user", "content":
                             "Step limit reached. Call finish with your report now."})
        message = chat_fn(messages, model)
        call = message.get("function_call")
        if not call:
            return message.get("content") or ""
        messages.append({"role": "assistant", "content": message.get("content"),
                         "function_call": call})
        try:
            params = json.loads(call.get("arguments") or "{}")
        except json.JSONDecodeError:
            params = {}
        if call.get("name") == "finish" or step == max_steps:
            return (params.get("report") or message.get("content")
                    or "Step limit reached before the model gave a report.")
        result = _run_step(params, assume_yes, run_fn, confirm_fn, find_fn, step)
        messages.append({"role": "function", "name": "run_tool", "content": result})
    return ""


def _run_step(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        params: Dict[str, Any], assume_yes: bool,
        run_fn: Callable[[List[str]], str], confirm_fn: Callable[[str], str],
        find_fn: Callable[[str], Optional[str]], step: int) -> str:
    tool = params.get("tool", "")
    path = find_fn(tool) if tool in ALLOWED_TOOLS else None
    if tool in ALLOWED_TOOLS and path is None:
        return f"error: {tool} is not installed on this machine; choose another tool"
    try:
        cmd = build_command(params, path or "")
    except ValueError as err:
        return f"error: {err}"
    print(f"\u001b[1;32mStep {step + 1}: {' '.join(cmd)}\u001b[0m  ({params.get('reason', '')})")
    if not assume_yes and confirm_fn("Run it? [y/N] ").strip().lower() != "y":
        return "the user declined to run this command; choose another step or finish"
    output = run_fn(cmd)
    print(output)
    return output
