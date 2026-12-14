"""GPTtrace main entry point module."""
# pylint: disable=invalid-name
#! /bin/env python
import argparse
import os

from gpttrace.analyze import analyze
from gpttrace.cmd import cmd
from gpttrace.execute import execute


def main() -> None:
    """
    Program entry.
    """
    parser = argparse.ArgumentParser(
        prog="GPTtrace",
        description="Use ChatGPT to write eBPF programs (bpftrace, etc.)",
    )
    parser.add_argument(
        "-c", "--cmd",
        help="Use the bcc tool to complete the trace task",
        nargs=2,
        metavar=("CMD_NAME", "QUERY"))
    parser.add_argument(
        "-v", "--verbose",
        help="Show more details",
        action="store_true")
    parser.add_argument(
        "-k", "--key",
        help="OpenAI API key, see https://platform.openai.com or passed through OPENAI_API_KEY",
        metavar="OPENAI_API_KEY")
    parser.add_argument(
        "-a", "--analyze",
        help="Investigate a performance problem in several steps, running one "
             "BCC tool per step and feeding its output back to the model",
        action="store_true")
    parser.add_argument(
        "--max-steps",
        help="Maximum number of tools --analyze may run (default: 5)",
        type=int, default=5)
    parser.add_argument(
        "-y", "--yes",
        help="With --analyze, run each tool without asking for confirmation",
        action="store_true")
    parser.add_argument('input_string', type=str, help='Your question or request for a bpf program')
    args = parser.parse_args()

    if os.getenv('OPENAI_API_KEY', args.key) is None:
        print("Either provide your access token through `-k` or through "
              "environment variable OPENAI_API_KEY")
        return
    if args.analyze:
        print(analyze(args.input_string, max_steps=args.max_steps, assume_yes=args.yes))
    elif args.cmd is not None:
        cmd(args.cmd[0], args.cmd[1], args.verbose)
    elif args.input_string is not None:
        execute(args.input_string, args.verbose)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
