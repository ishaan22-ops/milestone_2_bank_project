# LLM Fundamentals

A token is a model-readable text unit, not necessarily a whole word. The context window is the maximum prompt and completion text the model can process in one call. Hallucination occurs when the model produces plausible unsupported content. Bank answers require retrieval grounding because the model has no guaranteed knowledge of current policy.

The service reads prompt, completion and total tokens from the Azure OpenAI usage response. Every chat call is recorded in the audit store. Input questions are limited to `MAX_INPUT_CHARS`, currently 2,000 characters. Temperature is configurable, with 0.2 recommended for factual policy answers. Top-p is 0.9 and maximum output is 500 tokens for concise responses.

Cost per 1,000 questions must be calculated from logged average prompt/completion tokens and the current Azure price for the deployed models. Formula: `1000 × ((average_prompt / 1000 × input_price) + (average_completion / 1000 × output_price))`.
