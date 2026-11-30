# Explicit cache policy smoke

At source e96e856, ran `tally-agent eval --split test --limit 1` using
Ollama gemma4:e4b-it-qat and the shipped optimized prompt. Both DSPy caches
were disabled by the new default. The report retains the actual policy,
trajectory, result and unchanged-journal flag. One case passed; this is an
entrypoint smoke test, not a full model-regression claim. No production
prompt or tool contract changed. All 152 offline agent tests also passed.
