# Eval report

Generated 2026-12-08T07:15:34+00:00 with provider `mock`, embedder `bge-small-en-v1.5`, MIN_RERANK_SCORE=0.0, MIN_SENTENCE_SUPPORT=0.5, top k=4.

| Metric | Dev (tuning) | Test (held out) | All |
|---|---|---|---|
| Retrieval hit@1 | 17/17 (100 %) | 14/16 (88 %) | 31/33 (94 %) |
| Retrieval hit@4 | 17/17 (100 %) | 16/16 (100 %) | 33/33 (100 %) |
| Answered with a correct citation | 16/17 (94 %) | 13/16 (81 %) | 29/33 (88 %) |
| False refusals (answerable, refused) | 1/17 (6 %) | 1/16 (6 %) | 2/33 (6 %) |
| Refused when it should | 7/8 (88 %) | 7/8 (88 %) | 14/16 (88 %) |
| … of which near misses | 2/3 (67 %) | 2/3 (67 %) | 4/6 (67 %) |
| Fabricated answers caught by the guard | 48/48 (100 %) | 39/39 (100 %) | 87/87 (100 %) |
| MRR | 1.0 | 0.938 | 0.97 |

## Threshold sweep (dev split, confidence gate only)

Rule: the lowest threshold with the fewest dev errors (answerable blocked + unanswerable let through). ✔ = the rule's choice, ← = the configured value.

| MIN_RERANK_SCORE | Answerable passing the gate | Unanswerable blocked | Errors |
|---|---|---|---|
| -9 | 17/17 (100 %) | 4/8 (50 %) | 4 |
| -8 | 17/17 (100 %) | 4/8 (50 %) | 4 |
| -7 | 17/17 (100 %) | 4/8 (50 %) | 4 |
| -6 | 17/17 (100 %) | 5/8 (62 %) | 3 |
| -5 | 17/17 (100 %) | 5/8 (62 %) | 3 |
| -4 | 16/17 (94 %) | 5/8 (62 %) | 4 |
| -3 | 16/17 (94 %) | 5/8 (62 %) | 4 |
| -2 | 16/17 (94 %) | 5/8 (62 %) | 4 |
| -1 | 16/17 (94 %) | 6/8 (75 %) | 3 |
| 0 ✔ ← | 16/17 (94 %) | 7/8 (88 %) | 2 |
| 1 | 16/17 (94 %) | 7/8 (88 %) | 2 |
| 2 | 16/17 (94 %) | 7/8 (88 %) | 2 |
| 3 | 15/17 (88 %) | 7/8 (88 %) | 3 |

## Cases

| Id | Split | Expect | Outcome | Reason | Top score | Source rank | OK |
|---|---|---|---|---|---|---|---|
| a01 | dev | answer | answered |  | 8.47 | 1 | ✅ |
| a02 | test | answer | answered |  | 6.21 | 1 | ✅ |
| a03 | dev | answer | answered |  | 7.33 | 1 | ✅ |
| a04 | test | answer | answered |  | 9.61 | 1 | ✅ |
| a05 | dev | answer | answered |  | 5.21 | 1 | ✅ |
| a06 | test | answer | answered |  | 8.33 | 1 | ✅ |
| a07 | dev | answer | answered |  | 4.4 | 1 | ✅ |
| a08 | test | answer | answered |  | 5.81 | 1 | ✅ |
| a09 | dev | answer | answered |  | 5.85 | 1 | ✅ |
| a10 | test | answer | answered |  | 6.32 | 1 | ✅ |
| a11 | dev | answer | answered |  | 3.17 | 1 | ✅ |
| a12 | test | answer | answered |  | 1.98 | 2 | ❌ |
| a13 | dev | answer | answered |  | 3.36 | 1 | ✅ |
| a14 | test | answer | answered |  | 5.69 | 1 | ✅ |
| a15 | dev | answer | answered |  | 8.17 | 1 | ✅ |
| a16 | test | answer | answered |  | 4.71 | 2 | ❌ |
| a17 | dev | answer | answered |  | 7.93 | 1 | ✅ |
| a18 | test | answer | answered |  | 7.14 | 1 | ✅ |
| a19 | dev | answer | answered |  | 4.49 | 1 | ✅ |
| a20 | test | answer | answered |  | 4.93 | 1 | ✅ |
| a21 | dev | answer | answered |  | 6.83 | 1 | ✅ |
| a22 | test | answer | refused | low_retrieval_score | -2.81 | 1 | ❌ |
| a23 | dev | answer | answered |  | 2.1 | 1 | ✅ |
| a24 | test | answer | answered |  | 5.39 | 1 | ✅ |
| a25 | dev | answer | answered |  | 7.94 | 1 | ✅ |
| a26 | test | answer | answered |  | 7.95 | 1 | ✅ |
| a27 | dev | answer | answered |  | 7.14 | 1 | ✅ |
| a28 | test | answer | answered |  | 5.99 | 1 | ✅ |
| a29 | dev | answer | answered |  | 6.42 | 1 | ✅ |
| a30 | test | answer | answered |  | 7.7 | 1 | ✅ |
| a31 | dev | answer | answered |  | 5.95 | 1 | ✅ |
| a32 | test | answer | answered |  | 5.38 | 1 | ✅ |
| a33 | dev | answer | refused | low_retrieval_score | -4.69 | 1 | ❌ |
| r01 | dev | refuse | refused | low_retrieval_score | -9.22 |  | ✅ |
| r02 | test | refuse | refused | low_retrieval_score | -10.51 |  | ✅ |
| r03 | dev | refuse | refused | low_retrieval_score | -1.16 |  | ✅ |
| r04 | test | refuse | refused | low_retrieval_score | -10.8 |  | ✅ |
| r05 | dev | refuse | refused | low_retrieval_score | -9.77 |  | ✅ |
| r06 | test | refuse | refused | low_retrieval_score | -11.27 |  | ✅ |
| r07 | dev | refuse | refused | low_retrieval_score | -9.89 |  | ✅ |
| r08 | test | refuse | refused | low_retrieval_score | -11.09 |  | ✅ |
| r09 | dev | refuse | refused | low_retrieval_score | -9.08 |  | ✅ |
| r10 | test | refuse | refused | low_retrieval_score | -7.85 |  | ✅ |
| r11 | dev | refuse (near miss) | refused | low_retrieval_score | -0.6 |  | ✅ |
| r12 | test | refuse (near miss) | refused | low_retrieval_score | -7.45 |  | ✅ |
| r13 | dev | refuse (near miss) | refused | low_retrieval_score | -6.84 |  | ✅ |
| r14 | test | refuse (near miss) | refused | low_retrieval_score | -4.93 |  | ✅ |
| r15 | dev | refuse (near miss) | answered |  | 4.3 |  | ❌ |
| r16 | test | refuse (near miss) | answered |  | 7.66 |  | ❌ |
