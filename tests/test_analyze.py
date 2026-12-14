"""Tests for the multi-step analysis loop with a scripted model."""
# pylint: disable=missing-function-docstring,missing-class-docstring,too-few-public-methods
import json
import unittest

from gpttrace.analyze import analyze, build_command


def call(name, **args):
    return {"content": None, "function_call": {"name": name, "arguments": json.dumps(args)}}


class ScriptedModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages, model):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


class AnalyzeTest(unittest.TestCase):
    def run_loop(self, replies, **kw):
        model = ScriptedModel(replies)
        ran = []
        kw.setdefault("assume_yes", True)
        report = analyze("why is it slow", chat_fn=model,
                         run_fn=lambda cmd: ran.append(cmd) or "runq output",
                         find_fn=lambda name: f"/usr/sbin/{name}-bpfcc", **kw)
        return report, ran, model

    def test_runs_tool_and_feeds_output_back(self):
        report, ran, model = self.run_loop([
            call("run_tool", tool="runqlat", duration=5, reason="check scheduler"),
            call("finish", report="run queue latency is high"),
        ])
        self.assertEqual(report, "run queue latency is high")
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0][-5:], ["timeout", "--signal=INT", "--kill-after=5", "5",
                                       "/usr/sbin/runqlat-bpfcc"])
        self.assertEqual(model.seen[1][-1], {"role": "function", "name": "run_tool",
                                            "content": "runq output"})

    def test_rejects_unlisted_tool_and_unsafe_args(self):
        report, ran, model = self.run_loop([
            call("run_tool", tool="rm", duration=1, reason="x"),
            call("run_tool", tool="execsnoop", args=["; rm -rf /"], duration=1, reason="x"),
            call("finish", report="done"),
        ])
        self.assertEqual(ran, [])
        self.assertIn("not in the allowed list", model.seen[1][-1]["content"])
        self.assertIn("rejected arguments", model.seen[2][-1]["content"])
        self.assertEqual(report, "done")

    def test_step_limit_forces_a_report(self):
        report, ran, model = self.run_loop([
            call("run_tool", tool="profile", duration=3, reason="a"),
            call("run_tool", tool="profile", duration=3, reason="b"),
            call("run_tool", tool="profile", duration=3, reason="c"),
        ], max_steps=2)
        self.assertEqual(len(ran), 2)
        self.assertIn("Step limit reached", model.seen[2][-1]["content"])
        self.assertIn("Step limit reached", report)

    def test_declined_step_is_not_run(self):
        _, ran, model = self.run_loop([
            call("run_tool", tool="biolatency", duration=5, reason="disk"),
            call("finish", report="no data"),
        ], assume_yes=False, confirm_fn=lambda prompt: "n")
        self.assertEqual(ran, [])
        self.assertIn("declined", model.seen[1][-1]["content"])

    def test_duration_is_clamped(self):
        cmd = build_command({"tool": "runqlat", "duration": 999}, "/x/runqlat")
        self.assertIn("30", cmd)
        self.assertEqual(cmd[-1], "/x/runqlat")


if __name__ == "__main__":
    unittest.main()
