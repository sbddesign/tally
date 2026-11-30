"""Fail closed when an Ollama prompt cannot fit or the provider shifts it."""

from __future__ import annotations

import dspy
import litellm


class PromptOverflowError(RuntimeError):
    """The model could not be trusted to have seen the request and instructions."""


class GuardedOllamaLM(dspy.LM):
    """Check prompt size before inference and provider token counts afterwards.

    Ollama silently drops the beginning of an oversized chat prompt. DSPy's
    ContextWindowExceededError recovery cannot help because Ollama returns a
    successful completion. Raise a distinct error so ReAct cannot turn that
    completion into a tool decision or a fabricated final answer.
    """

    def _prompt_tokens(self, prompt, messages) -> int:
        content = messages or [{"role": "user", "content": prompt}]
        try:
            return litellm.token_counter(model=self.model, messages=content)
        except Exception as error:
            raise PromptOverflowError("Could not verify the Ollama prompt size") from error

    def _preflight(self, prompt, messages, kwargs) -> int:
        estimate = self._prompt_tokens(prompt, messages)
        num_ctx = int(kwargs.get("num_ctx", self.kwargs["num_ctx"]))
        max_tokens = int(kwargs.get("max_tokens", self.kwargs["max_tokens"]))
        # Reserve the configured completion allowance plus tokenizer variance.
        limit = num_ctx - max_tokens - 512
        if estimate > limit:
            raise PromptOverflowError(
                f"Ollama prompt needs about {estimate} tokens but only {limit} "
                f"of {num_ctx} are available before the response allowance"
            )
        return estimate

    @staticmethod
    def _verify(response, estimate: int, num_ctx: int) -> None:
        usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
        actual = usage.get("prompt_tokens") if isinstance(usage, dict) else getattr(usage, "prompt_tokens", None)
        completion = (
            usage.get("completion_tokens") if isinstance(usage, dict) else getattr(usage, "completion_tokens", None)
        )
        if type(actual) is not int:
            raise PromptOverflowError("Ollama did not report its evaluated prompt token count")
        if type(completion) is not int:
            raise PromptOverflowError("Ollama did not report its generated completion token count")
        if actual + completion >= num_ctx:
            raise PromptOverflowError(f"Ollama filled its {num_ctx}-token context during generation")
        # LiteLLM's count is approximate, so require both a large absolute and
        # relative gap. The observed 16k failure shifts ~20k tokens to 8195.
        if estimate - actual > 1024 and actual < estimate * 0.85:
            raise PromptOverflowError(f"Ollama evaluated only {actual} prompt tokens; about {estimate} were sent")

    def forward(self, prompt=None, messages=None, **kwargs):
        estimate = self._preflight(prompt, messages, kwargs)
        response = super().forward(prompt=prompt, messages=messages, **kwargs)
        self._verify(response, estimate, int(kwargs.get("num_ctx", self.kwargs["num_ctx"])))
        return response

    async def aforward(self, prompt=None, messages=None, **kwargs):
        estimate = self._preflight(prompt, messages, kwargs)
        response = await super().aforward(prompt=prompt, messages=messages, **kwargs)
        self._verify(response, estimate, int(kwargs.get("num_ctx", self.kwargs["num_ctx"])))
        return response
