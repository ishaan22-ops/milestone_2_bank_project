# Gen AI Experiments

Run each experiment by changing one variable and using `eval/evaluation.csv`. Record date, configuration, accuracy and conclusion.

| ID | Variable | Tested values | Measure | Status |
|---|---|---|---|---|
| E1 | Prompt | plain, structured, few-shot | accuracy and JSON compliance | template v1 few-shot |
| E2 | Temperature | 0.0, 0.3, 0.7, 1.0 | consistency across five repeats | pending Azure run |
| E3 | Chunk size | 300, 600, 1000 | retrieval hit rate and correctness | starting 600 |
| E4 | Top-k | 2, 4, 8 | accuracy, cost and latency | starting 4 |
| E5 | Grounding | RAG versus model-only | unsupported statements | RAG baseline |

Recommended starting configuration: 600-token chunks, 80-token overlap, top-k 4, similarity threshold 0.75, temperature 0.2, top-p 0.9, 500 output tokens. Replace with measured recommendations after the Azure evaluation run.
