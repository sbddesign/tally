"""Run one serial local-model job from the selected candidate checkout."""
import argparse
import os
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--reports-dir')
parser.add_argument('command', nargs=argparse.REMAINDER)
args = parser.parse_args()
if not args.command:
    parser.error('a uv command is required')
environment = os.environ.copy()
environment.update({
    'PYTHONUNBUFFERED': '1',
    'TALLY_AGENT_PROVIDER': 'ollama',
    'TALLY_AGENT_MODEL': 'gemma4:e4b-it-qat',
    'TALLY_AGENT_API_BASE': 'http://127.0.0.1:11434',
    'TALLY_AGENT_TEMPERATURE': '0',
    'TALLY_AGENT_MAX_TOKENS': '4000',
    'TALLY_AGENT_NUM_CTX': '32768',
    'TALLY_AGENT_THINK': '0',
})
if args.reports_dir:
    environment['TALLY_AGENT_REPORTS_DIR'] = args.reports_dir
raise SystemExit(subprocess.run(['uv', 'run', '--no-sync', *args.command], env=environment).returncode)
